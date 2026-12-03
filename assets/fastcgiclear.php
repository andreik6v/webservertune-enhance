<?php

/**
 * Plugin Name: Clear cache after update
 * Description: Clears Nginx FastCGI cache on plugin/theme/core updates, on content changes (publishing/editing posts & pages, comments) and on WooCommerce stock, variation and scheduled-sale changes.
 * Version: 1.2.0
 * Author: rdbf
 */

if (! defined('ABSPATH') || ! function_exists('add_action')) {
    exit;
}

/**
 * Write the cache=stale flag the fastcgiclear daemon watches for.
 * Cheap and idempotent — the daemon debounces, so firing it often is fine.
 */
function fastcgiclear_set_cache_stale()
{
    $home = getenv('HOME');

    // Fallback to POSIX system user home directory if HOME env is not set
    if (empty($home) && function_exists('posix_getpwuid') && function_exists('posix_getuid')) {
        $user_info = posix_getpwuid(posix_getuid());
        if (! empty($user_info['dir'])) {
            $home = $user_info['dir'];
        }
    }

    if (empty($home)) {
        return;
    }

    $flag_file = rtrim($home, '/') . '/clear.cache';

    // Verify directory or file is writable before writing to prevent notices
    $dir = dirname($flag_file);
    if (is_writable($dir) || (file_exists($flag_file) && is_writable($flag_file))) {
        @file_put_contents($flag_file, "cache=stale\n");
    }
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
 * Skips autosaves, revisions, auto-drafts, and non-public post types so we
 * don't purge on irrelevant background activity.
 *
 * @param string   $new_status The new post status.
 * @param string   $old_status The old post status.
 * @param \WP_Post $post       The post object.
 */
function fastcgiclear_on_post_transition($new_status, $old_status, $post)
{
    if (wp_is_post_revision($post) || wp_is_post_autosave($post)) {
        return;
    }
    if ('auto-draft' === $new_status && 'auto-draft' === $old_status) {
        return;
    }

    $post_type = get_post_type($post);
    if ($post_type && ! is_post_type_viewable($post_type)) {
        return;
    }

    // Purge when something becomes (or stops being) publicly visible,
    // or when an already-published item is edited.
    if ('publish' === $new_status || 'publish' === $old_status) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('transition_post_status', 'fastcgiclear_on_post_transition', 10, 3);

// Permanent deletion of a published item.
add_action('delete_post', 'fastcgiclear_set_cache_stale', 10, 0);

/* -------------------------------------------------------------------------
 * Comments — new, edited, or status change (approve / spam / trash)
 * ---------------------------------------------------------------------- */

/**
 * Only purge for comments that are (or are becoming) approved and therefore
 * visible on the page. Avoids purging for comments sitting in moderation/spam.
 *
 * @param int        $comment_id       The comment ID.
 * @param int|string $comment_approved 1 if approved, 0 if not, or approval status.
 */
function fastcgiclear_on_comment_post($comment_id, $comment_approved)
{
    if (1 === $comment_approved || '1' === $comment_approved || 'approve' === $comment_approved) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('comment_post', 'fastcgiclear_on_comment_post', 10, 2);

add_action('edit_comment', 'fastcgiclear_set_cache_stale', 10, 0);

/**
 * Fires on comment status changes.
 *
 * @param string      $new_status The new status.
 * @param string      $old_status The old status.
 * @param \WP_Comment $comment    The comment object.
 */
function fastcgiclear_on_comment_transition($new_status, $old_status, $comment)
{
    if ('approved' === $new_status || 'approved' === $old_status) {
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

    if (in_array($option, $critical_options, true)) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('updated_option', 'fastcgiclear_on_option_update', 10, 1);

// Navigation menu updates
add_action('wp_update_nav_menu', 'fastcgiclear_set_cache_stale', 10, 0);

// Customizer changes
add_action('customize_save_after', 'fastcgiclear_set_cache_stale', 10, 0);

// Active theme changes
add_action('switch_theme', 'fastcgiclear_set_cache_stale', 10, 0);

// Plugin activation/deactivation changes
add_action('activated_plugin', 'fastcgiclear_set_cache_stale', 10, 0);
add_action('deactivated_plugin', 'fastcgiclear_set_cache_stale', 10, 0);

/* -------------------------------------------------------------------------
 * WooCommerce — stock, variations, scheduled sales
 *
 * Product saves from wp-admin, quick/bulk edit and CSV imports already purge
 * through transition_post_status. These cover the changes that do not go
 * through it: stock updated by orders, refunds and cancellations, variation
 * edits (variations are not a viewable post type) and scheduled sale prices.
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
 * Remember the quantity before it changes, so a restock that hides an
 * "Only 2 left" message is noticed. When the change comes from saving the
 * product (wp-admin, REST API) the object already holds the new value, so the
 * saved one is read from get_data(), which keeps it until the save completes.
 *
 * @param \WC_Product $product The product whose stock is about to change.
 */
function fastcgiclear_remember_stock($product)
{
    if (! is_object($product) || ! method_exists($product, 'get_id') || ! method_exists($product, 'get_stock_quantity')) {
        return;
    }
    $data = method_exists($product, 'get_data') ? $product->get_data() : null;
    $GLOBALS['fastcgiclear_stock_before'][$product->get_id()] = (is_array($data) && array_key_exists('stock_quantity', $data))
        ? $data['stock_quantity']
        : $product->get_stock_quantity();
}
add_action('woocommerce_product_before_set_stock', 'fastcgiclear_remember_stock', 10, 1);
add_action('woocommerce_variation_before_set_stock', 'fastcgiclear_remember_stock', 10, 1);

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
    if (null === $qty || '' === $qty) {
        return false;
    }
    if (method_exists($product, 'managing_stock') && ! $product->managing_stock()) {
        return false;
    }
    $format = get_option('woocommerce_stock_format', '');
    if ('no_amount' === $format) {
        return false;
    }
    if ('low_amount' === $format) {
        $low = function_exists('wc_get_low_stock_amount')
            ? wc_get_low_stock_amount($product)
            : get_option('woocommerce_notify_low_stock_amount', 2);
        return (float) $qty <= (float) $low;
    }
    return true;
}

/**
 * Stock quantity changed. Purge only when visitors see the quantity, before
 * or after the change: with "Never show quantity" an ordinary sale leaves the
 * cache alone, and the stock status hooks above still catch "out of stock".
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
        if ((string) $old === (string) $new) {
            return;
        }
    }
    if (fastcgiclear_stock_amount_shown($product, $new) || ($known && fastcgiclear_stock_amount_shown($product, $old))) {
        fastcgiclear_set_cache_stale();
    }
}
add_action('woocommerce_product_set_stock', 'fastcgiclear_on_stock_set', 10, 1);
add_action('woocommerce_variation_set_stock', 'fastcgiclear_on_stock_set', 10, 1);

// Variations saved from the product screen, one by one or in bulk
add_action('woocommerce_save_product_variation', 'fastcgiclear_set_cache_stale', 10, 0);
add_action('woocommerce_bulk_edit_variations', 'fastcgiclear_set_cache_stale', 10, 0);

// Scheduled sale prices starting or ending (daily wc_scheduled_sales cron)
add_action('wc_after_products_starting_sales', 'fastcgiclear_set_cache_stale', 10, 0);
add_action('wc_after_products_ending_sales', 'fastcgiclear_set_cache_stale', 10, 0);
