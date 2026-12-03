<?php

/**
 * Plugin Name: Clear cache after update
 * Description: Clears Nginx FastCGI cache on plugin/theme/core updates, on content changes (posts & pages, comments, categories & tags, media, widgets, Site Editor), on Elementor CSS regeneration and on WooCommerce stock, price, variation and scheduled-sale changes. Adds a "Clear cache" button to the toolbar for administrators.
 * Version: 1.3.0
 * Author: rdbf
 */

if (! defined('ABSPATH') || ! function_exists('add_action')) {
    exit;
}

/**
 * Write the cache=stale flag the fastcgiclear daemon watches for.
 *
 * @return bool Whether the flag was written.
 */
function fastcgiclear_write_flag()
{
    $home = getenv('HOME');

    // Fall back to the system user's home directory if HOME is not set (or is
    // "/", as some PHP-FPM and cron environments set it)
    if ((empty($home) || '/' === $home) && function_exists('posix_getpwuid') && function_exists('posix_getuid')) {
        $user_info = posix_getpwuid(posix_getuid());
        if (! empty($user_info['dir'])) {
            $home = $user_info['dir'];
        }
    }

    if (empty($home) || '/' === $home) {
        return false;
    }

    // @: an open_basedir limited to the site's folder or a read-only home must
    // not print warnings into pages, JSON responses or redirects.
    $flag = "cache=stale\n";
    return strlen($flag) === @file_put_contents(rtrim($home, '/') . '/clear.cache', $flag, LOCK_EX);
}

/**
 * Ask for the cache to be cleared once this request ends. A bulk edit, an
 * import or an order with many items fires many hooks; the flag is written
 * once, after all of the request's changes are saved.
 */
function fastcgiclear_set_cache_stale()
{
    static $queued = false;
    if (! $queued) {
        $queued = true;
        register_shutdown_function('fastcgiclear_write_flag');
    }
}

/**
 * Whether a published post of this type shows on the site: viewable post
 * types, Site Editor content (block themes: templates, template parts,
 * global styles, navigation menus and synced patterns appear on every page
 * that uses them), classic menu items and variations of a published product.
 *
 * @param \WP_Post $post The post.
 * @return bool
 */
function fastcgiclear_type_shows($post)
{
    $post_type = get_post_type($post);
    if (! $post_type) {
        return false;
    }
    if (in_array($post_type, ['wp_template', 'wp_template_part', 'wp_global_styles', 'wp_navigation', 'wp_block', 'nav_menu_item'], true)) {
        return true;
    }
    if ('product_variation' === $post_type) {
        return ! empty($post->post_parent) && 'publish' === get_post_status($post->post_parent);
    }
    return is_post_type_viewable($post_type);
}

/* -------------------------------------------------------------------------
 * Updates (original behaviour)
 * ---------------------------------------------------------------------- */
add_action('upgrader_process_complete', 'fastcgiclear_set_cache_stale', 10, 0);

/* -------------------------------------------------------------------------
 * Posts & pages — publish, edit, trash, delete
 * ---------------------------------------------------------------------- */

/**
 * Fires on any post status transition (publish, update, trash, etc.).
 * Skips autosaves, revisions, auto-drafts, and post types that do not show
 * on the site so we don't purge on irrelevant background activity.
 *
 * @param string   $new_status The new post status.
 * @param string   $old_status The old post status.
 * @param \WP_Post $post       The post object.
 */
function fastcgiclear_on_post_transition($new_status, $old_status, $post)
{
    // Purge when something becomes (or stops being) publicly visible,
    // or when an already-published item is edited.
    if ('publish' !== $new_status && 'publish' !== $old_status) {
        return;
    }
    if (wp_is_post_revision($post) || wp_is_post_autosave($post) || ! fastcgiclear_type_shows($post)) {
        return;
    }
    fastcgiclear_set_cache_stale();
}
add_action('transition_post_status', 'fastcgiclear_on_post_transition', 10, 3);

/**
 * Permanent deletion of a published item or of a media file. Drafts,
 * auto-drafts (deleted daily by WordPress), revisions, trashed posts (purged
 * when trashed) and internal post types are left alone.
 *
 * @param int           $post_id Post ID.
 * @param \WP_Post|null $post    The post (WordPress 5.5+).
 */
function fastcgiclear_on_post_delete($post_id, $post = null)
{
    if (! is_object($post)) {
        $post = get_post($post_id);
    }
    if (! $post) {
        return;
    }
    if ('attachment' === $post->post_type
        || ('publish' === $post->post_status && fastcgiclear_type_shows($post))) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('delete_post', 'fastcgiclear_on_post_delete', 10, 2);

/* -------------------------------------------------------------------------
 * Comments — new, edited, or status change (approve / spam / trash)
 * ---------------------------------------------------------------------- */

/**
 * Whether comments on this post are shown on the site: a published post of
 * a type that shows. Comments on drafts and orders are not.
 *
 * @param int $post_id The post the comment belongs to.
 * @return bool
 */
function fastcgiclear_comments_show($post_id)
{
    $post = $post_id ? get_post($post_id) : null;
    return $post && 'publish' === get_post_status($post) && fastcgiclear_type_shows($post);
}

/**
 * Whether this comment is of a kind shown on the site, on a post whose
 * comments are shown. Editor notes, their reactions and WooCommerce order
 * notes never are.
 *
 * @param \WP_Comment $comment The comment.
 * @return bool
 */
function fastcgiclear_comment_can_show($comment)
{
    return is_object($comment)
        && ! in_array($comment->comment_type ?? '', ['note', 'reaction', 'order_note'], true)
        && fastcgiclear_comments_show($comment->comment_post_ID ?? 0);
}

/**
 * An approved comment was added or edited. Pending, spam and trashed
 * comments are not shown, so they leave the cache alone. wp_insert_comment
 * covers comments from the site's form and from the REST API, which does not
 * fire comment_post.
 *
 * @param int              $comment_id The comment ID.
 * @param \WP_Comment|null $comment    The comment, when the hook passes it.
 */
function fastcgiclear_on_comment_change($comment_id, $comment = null)
{
    if (! is_object($comment)) {
        $comment = get_comment($comment_id);
    }
    if ($comment && '1' === (string) $comment->comment_approved && fastcgiclear_comment_can_show($comment)) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('wp_insert_comment', 'fastcgiclear_on_comment_change', 10, 2);
add_action('edit_comment', 'fastcgiclear_on_comment_change', 10, 1);

/**
 * Fires on comment status changes: approved, unapproved, spam, trash, and
 * permanent deletion ("delete", after the comment is gone).
 *
 * @param string      $new_status The new status.
 * @param string      $old_status The old status.
 * @param \WP_Comment $comment    The comment object.
 */
function fastcgiclear_on_comment_transition($new_status, $old_status, $comment)
{
    if (('approved' === $new_status || 'approved' === $old_status) && fastcgiclear_comment_can_show($comment)) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('transition_comment_status', 'fastcgiclear_on_comment_transition', 10, 3);

/* -------------------------------------------------------------------------
 * General site changes — options, customizer, menus, themes, plugins
 * ---------------------------------------------------------------------- */

/**
 * Clear cache on critical option updates (e.g. site settings, widgets, theme, plugins).
 *
 * @param string $option The name of the updated option.
 */
function fastcgiclear_on_option_update($option)
{
    $critical_options = [
        'blogname',
        'blogdescription',
        'siteurl',
        'home',
        'sidebars_widgets',
        'permalink_structure',
        'show_on_front',
        'page_on_front',
        'page_for_posts',
    ];

    // Widget content lives in its own option per widget type (widget_block,
    // widget_text, ...); sidebars_widgets only changes when widgets are
    // added, removed or moved.
    if (in_array($option, $critical_options, true) || 0 === strpos((string) $option, 'widget_')) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('updated_option', 'fastcgiclear_on_option_update', 10, 1);

// Navigation menu updates and deletions
add_action('wp_update_nav_menu', 'fastcgiclear_set_cache_stale', 10, 0);
add_action('wp_delete_nav_menu', 'fastcgiclear_set_cache_stale', 10, 0);

// Customizer changes
add_action('customize_save_after', 'fastcgiclear_set_cache_stale', 10, 0);

// Active theme changes
add_action('switch_theme', 'fastcgiclear_set_cache_stale', 10, 0);

// Plugin activation/deactivation changes
add_action('activated_plugin', 'fastcgiclear_set_cache_stale', 10, 0);
add_action('deactivated_plugin', 'fastcgiclear_set_cache_stale', 10, 0);

/* -------------------------------------------------------------------------
 * Categories, tags and media
 * ---------------------------------------------------------------------- */

/**
 * A term of a public taxonomy was edited or deleted (category or product
 * category renamed, description changed): its archive and every page that
 * lists it change. WooCommerce product attributes (pa_*) are usually not
 * public, but their term names show in product pages and variation pickers.
 *
 * @param int    $term_id  Term ID.
 * @param int    $tt_id    Term taxonomy ID.
 * @param string $taxonomy Taxonomy slug.
 */
function fastcgiclear_on_term_change($term_id, $tt_id, $taxonomy)
{
    if ((function_exists('taxonomy_is_product_attribute') && taxonomy_is_product_attribute($taxonomy))
        || ! function_exists('is_taxonomy_viewable') || is_taxonomy_viewable($taxonomy)) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('edited_term', 'fastcgiclear_on_term_change', 10, 3);
add_action('delete_term', 'fastcgiclear_on_term_change', 10, 3);

// Media details edited (alt text, caption, title). Attachments never reach
// the "publish" status, so transition_post_status does not cover them.
add_action('edit_attachment', 'fastcgiclear_set_cache_stale', 10, 0);

/* -------------------------------------------------------------------------
 * Page builders
 * ---------------------------------------------------------------------- */

// Elementor "Regenerate CSS & Data": cached pages would still link to the
// CSS files Elementor has just deleted.
add_action('elementor/core/files/clear_cache', 'fastcgiclear_set_cache_stale', 10, 0);

/* -------------------------------------------------------------------------
 * WooCommerce — stock, variations, scheduled sales
 *
 * Product saves from wp-admin, quick/bulk edit and CSV imports already purge
 * through transition_post_status. These cover the changes that do not go
 * through it: stock updated by orders, refunds and cancellations, variation
 * edits (variations are not a viewable post type), price changes saved
 * without a post update (REST API, code) and scheduled sale prices.
 * ---------------------------------------------------------------------- */

/**
 * Stock status changed (in stock, out of stock, on backorder). WooCommerce
 * fires these only when the status really changes, for example when an order
 * takes the last item, and every product, shop and category page shows it.
 */
add_action('woocommerce_product_set_stock_status', 'fastcgiclear_set_cache_stale', 10, 0);
add_action('woocommerce_variation_set_stock_status', 'fastcgiclear_set_cache_stale', 10, 0);

/** Stock quantities seen just before WooCommerce changes them, by product ID. */
$GLOBALS['fastcgiclear_stock_before'] = [];

/**
 * Remember the quantity before it changes, so a restock, or a sale that
 * hides an "Only 2 left" message, is noticed. Orders and refunds
 * (wc_update_product_stock()) fire this before touching the object, so it
 * still holds the old value. A product save (wp-admin, REST API) has already
 * set the new value; the saved one is then read from get_data(), which keeps
 * it until the save completes but loads all the product's meta, so only then.
 *
 * @param \WC_Product $product The product whose stock is about to change.
 */
function fastcgiclear_remember_stock($product)
{
    if (! is_object($product) || ! method_exists($product, 'get_id') || ! method_exists($product, 'get_stock_quantity')) {
        return;
    }
    $pending = method_exists($product, 'get_changes') && array_key_exists('stock_quantity', (array) $product->get_changes());
    $data    = $pending && method_exists($product, 'get_data') ? $product->get_data() : null;
    $GLOBALS['fastcgiclear_stock_before'][$product->get_id()] = (is_array($data) && array_key_exists('stock_quantity', $data))
        ? $data['stock_quantity']
        : $product->get_stock_quantity();
}
add_action('woocommerce_product_before_set_stock', 'fastcgiclear_remember_stock', 10, 1);
add_action('woocommerce_variation_before_set_stock', 'fastcgiclear_remember_stock', 10, 1);

/**
 * Whether WooCommerce tracks this product's stock quantity.
 *
 * @param \WC_Product $product The product.
 * @return bool
 */
function fastcgiclear_manages_stock($product)
{
    return ! method_exists($product, 'managing_stock') || $product->managing_stock();
}

/**
 * Whether the shop shows this stock quantity to visitors
 * (WooCommerce → Settings → Products → Inventory → Stock display format).
 *
 * @param \WC_Product     $product The product.
 * @param int|float|null $qty     A stock quantity.
 * @return bool
 */
function fastcgiclear_stock_amount_shown($product, $qty)
{
    if (! is_numeric($qty) || (float) $qty <= 0 || ! fastcgiclear_manages_stock($product)) {
        // none left: the page says "Out of stock" or "Available on backorder"
        return false;
    }
    // The Product Stock Indicator block shows "N left in stock" for products
    // whose backorders notify the customer, whatever the display format.
    if (method_exists($product, 'backorders_require_notification') && $product->backorders_require_notification()) {
        return true;
    }
    $format = get_option('woocommerce_stock_format', '');
    if ('no_amount' === $format) {
        return false;
    }
    if ('low_amount' === $format) {
        $low = function_exists('wc_get_low_stock_amount') && class_exists('WC_Product') && $product instanceof WC_Product
            ? wc_get_low_stock_amount($product)
            : get_option('woocommerce_notify_low_stock_amount', 2);
        return (float) $qty <= (float) $low;
    }
    return true;
}

/**
 * Stock quantity changed. Purge when visitors see the quantity, before or
 * after the change, and when stock goes up: the quantity box on product
 * pages is capped at the stock, whatever the display format, so a cached page
 * would keep the old limit after a restock or a refund. Ordinary sales lower
 * the stock; with "Never show quantity" they leave the cache alone (the cart
 * refuses quantities above the stock) and the stock status hooks above still
 * catch "out of stock". When the quantity before the change is unknown
 * (WooCommerce before 4.9 has no "before" hook) and quantities are shown, it
 * may have been shown, so the cache is cleared.
 *
 * @param \WC_Product $product The product whose stock changed.
 */
function fastcgiclear_on_stock_set($product)
{
    if (! is_object($product) || ! method_exists($product, 'get_id') || ! method_exists($product, 'get_stock_quantity')) {
        fastcgiclear_set_cache_stale();
        return;
    }
    $id     = $product->get_id();
    $new    = $product->get_stock_quantity();
    $before = &$GLOBALS['fastcgiclear_stock_before'];
    $known  = is_array($before) && array_key_exists($id, $before);
    $old    = $known ? $before[$id] : null;
    if ($known) {
        unset($before[$id]);
        if ((string) $old === (string) $new || (is_numeric($old) && is_numeric($new) && (float) $old === (float) $new)) {
            return;
        }
    }
    // With backorders allowed the quantity box has no limit.
    $restocked = $known && is_numeric($old) && is_numeric($new) && (float) $new > (float) $old && (float) $new > 0
        && fastcgiclear_manages_stock($product)
        && ! (method_exists($product, 'backorders_allowed') && $product->backorders_allowed());
    $unknown   = ! $known && fastcgiclear_manages_stock($product)
        && 'no_amount' !== get_option('woocommerce_stock_format', '');
    if ($restocked || $unknown
        || fastcgiclear_stock_amount_shown($product, $new)
        || ($known && fastcgiclear_stock_amount_shown($product, $old))) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('woocommerce_product_set_stock', 'fastcgiclear_on_stock_set', 10, 1);
add_action('woocommerce_variation_set_stock', 'fastcgiclear_on_stock_set', 10, 1);

/**
 * Whether this product or variation is published and shows on the site.
 *
 * @param int $product_id Product or variation ID.
 * @return bool
 */
function fastcgiclear_product_shows($product_id)
{
    $post = $product_id ? get_post($product_id) : null;
    return $post && 'publish' === $post->post_status && fastcgiclear_type_shows($post);
}

/**
 * Prices, or the stock settings behind the quantity box and the stock
 * message, changed by a product save that did not update the post: the REST
 * API, imports and code calling $product->save(), variations saved anywhere.
 *
 * @param \WC_Product $product       The saved product or variation.
 * @param string[]    $updated_props The properties that changed.
 */
function fastcgiclear_on_product_props($product, $updated_props)
{
    $shown_props = [
        'regular_price', 'sale_price', 'date_on_sale_from', 'date_on_sale_to',
        'manage_stock', 'backorders', 'low_stock_amount',
    ];
    if (! is_array($updated_props) || ! array_intersect($shown_props, $updated_props)) {
        return;
    }
    if (! is_object($product) || ! method_exists($product, 'get_id')) {
        fastcgiclear_set_cache_stale();
        return;
    }
    if (fastcgiclear_product_shows($product->get_id())) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('woocommerce_product_object_updated_props', 'fastcgiclear_on_product_props', 10, 2);

/**
 * A product's own sale schedule started or ended (WooCommerce 10.5+, Action
 * Scheduler). WooCommerce changes only the active price, then writes it
 * directly to the database, so no other hook here sees it. Runs after
 * WooCommerce's own handler; the flag is written when the request ends.
 *
 * @param int $product_id Product or variation ID.
 */
function fastcgiclear_on_product_scheduled_sale($product_id)
{
    if (fastcgiclear_product_shows($product_id)) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('wc_product_start_scheduled_sale', 'fastcgiclear_on_product_scheduled_sale', 20, 1);
add_action('wc_product_end_scheduled_sale', 'fastcgiclear_on_product_scheduled_sale', 20, 1);

// Variations saved from the product screen, one by one or in bulk
add_action('woocommerce_save_product_variation', 'fastcgiclear_set_cache_stale', 10, 0);
add_action('woocommerce_bulk_edit_variations', 'fastcgiclear_set_cache_stale', 10, 0);

// Scheduled sale prices starting or ending (daily wc_scheduled_sales cron,
// also the safety net for the per-product schedules above)
add_action('wc_after_products_starting_sales', 'fastcgiclear_set_cache_stale', 10, 0);
add_action('wc_after_products_ending_sales', 'fastcgiclear_set_cache_stale', 10, 0);

/* -------------------------------------------------------------------------
 * "Clear cache" toolbar button, for users who can manage the site
 * ---------------------------------------------------------------------- */

/**
 * Text in Romanian on Romanian sites, in English elsewhere.
 *
 * @param string $en English text.
 * @param string $ro Romanian text.
 * @return string
 */
function fastcgiclear_text($en, $ro)
{
    $locale = function_exists('get_user_locale') ? get_user_locale() : (function_exists('get_locale') ? get_locale() : '');
    $locale = (string) $locale;
    return 'ro' === $locale || 0 === strpos($locale, 'ro_') ? $ro : $en;
}

/**
 * Add the button to the toolbar, in wp-admin and on the site.
 *
 * @param \WP_Admin_Bar $admin_bar The toolbar.
 */
function fastcgiclear_admin_bar_button($admin_bar)
{
    if (! is_object($admin_bar) || ! current_user_can('manage_options')) {
        return;
    }
    $admin_bar->add_node([
        'id'    => 'fastcgiclear-purge',
        'title' => fastcgiclear_text('Clear cache', 'Golește cache-ul'),
        'href'  => wp_nonce_url(admin_url('admin-post.php?action=fastcgiclear_purge'), 'fastcgiclear_purge'),
        'meta'  => ['title' => fastcgiclear_text('Clear the server page cache for this site', 'Golește cache-ul de pagini de pe server pentru acest site')],
    ]);
}
add_action('admin_bar_menu', 'fastcgiclear_admin_bar_button', 100, 1);

/**
 * Handle the button: check the user and the nonce, write the flag now, go
 * back. In wp-admin a notice then says whether it worked.
 */
function fastcgiclear_handle_purge_request()
{
    if (! current_user_can('manage_options')) {
        wp_die(fastcgiclear_text('You are not allowed to clear the cache.', 'Nu ai dreptul să golești cache-ul.'), 403);
    }
    check_admin_referer('fastcgiclear_purge');
    $written = fastcgiclear_write_flag();

    $back = wp_get_referer();
    if (! $back) {
        $back = fastcgiclear_admin_home();
    }
    // Notices show only in wp-admin; on the site the parameter would only
    // leave the page uncached for this URL. A failure is always shown, in
    // wp-admin if the button was used on the site.
    if (! fastcgiclear_is_admin_url($back)) {
        if ($written) {
            wp_safe_redirect($back);
            exit;
        }
        $back = fastcgiclear_admin_home();
    }
    wp_safe_redirect(add_query_arg('fastcgiclear_purged', $written ? '1' : '0', $back));
    exit;
}
add_action('admin_post_fastcgiclear_purge', 'fastcgiclear_handle_purge_request', 10, 0);

/**
 * The wp-admin dashboard as a path (/wp-admin/). wp_safe_redirect() only
 * accepts the site's own host, which is not the admin's when wp-admin is
 * served from another host; a path stays on the host of this request.
 *
 * @return string
 */
function fastcgiclear_admin_home()
{
    $path = parse_url(admin_url(), PHP_URL_PATH);
    return $path ? $path : admin_url();
}

/**
 * Whether a URL (absolute, or a path such as /wp-admin/edit.php) is in
 * wp-admin or the network admin.
 *
 * @param string $url The URL.
 * @return bool
 */
function fastcgiclear_is_admin_url($url)
{
    $bases = [admin_url()];
    if (function_exists('network_admin_url')) {
        $bases[] = network_admin_url();
    }
    foreach ($bases as $base) {
        $candidates = [$base];
        $path = (string) parse_url($base, PHP_URL_PATH);
        if ('' !== $path && '/' !== $path) {
            $candidates[] = $path;
        }
        foreach ($candidates as $c) {
            $bare = rtrim($c, '/');
            if (0 === strpos($url, $c) || $bare === $url || 0 === strpos($url, $bare . '?')) {
                return true;
            }
        }
    }
    return false;
}

/**
 * Confirm in wp-admin after the button was used. The server clears the cache
 * within seconds of the request.
 */
function fastcgiclear_purge_notice()
{
    if (! isset($_GET['fastcgiclear_purged']) || ! current_user_can('manage_options')) {
        return;
    }
    if ('1' === $_GET['fastcgiclear_purged']) {
        echo '<div class="notice notice-success is-dismissible"><p>'
            . esc_html(fastcgiclear_text('The page cache will be cleared within a few seconds.', 'Cache-ul de pagini va fi golit în câteva secunde.'))
            . '</p></div>';
    } elseif ('0' === $_GET['fastcgiclear_purged']) {
        echo '<div class="notice notice-error is-dismissible"><p>'
            . esc_html(fastcgiclear_text('The page cache could not be cleared. Please contact support.', 'Cache-ul de pagini nu a putut fi golit. Te rugăm să contactezi suportul.'))
            . '</p></div>';
    }
}
add_action('admin_notices', 'fastcgiclear_purge_notice', 10, 0);
add_action('network_admin_notices', 'fastcgiclear_purge_notice', 10, 0);

/**
 * Remove the parameter from the address bar once the notice is shown, so a
 * reload does not show it again.
 *
 * @param string[] $args Query arguments WordPress removes.
 * @return string[]
 */
function fastcgiclear_removable_query_args($args)
{
    $args[] = 'fastcgiclear_purged';
    return $args;
}
add_filter('removable_query_args', 'fastcgiclear_removable_query_args');
