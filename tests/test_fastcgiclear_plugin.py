#!/usr/bin/env python3
"""
Tests for assets/fastcgiclear.php (the mu-plugin that writes cache=stale to
~/clear.cache).

WooCommerce hooks:

- stock status changes, variation edits and scheduled sales always purge;
- stock quantity changes purge only when visitors see the quantity (stock
  display format "always", "only when low" before or after the change), for
  both ways WooCommerce changes stock: wc_update_product_stock() (orders,
  refunds) and a product save (wp-admin, REST API), where the object already
  holds the new value when the "before" hook fires;
- the plugin's older hooks still purge.

Site changes (1.3.0):

- Site Editor content (templates, template parts, global styles, navigation,
  synced patterns) purges although those post types are not viewable; other
  non-viewable types still do not;
- widget content options (widget_*), public taxonomy term edits and deletions,
  media edits and Elementor's CSS regeneration purge;
- the toolbar button is shown only to users who can manage options, checks the
  nonce, sets the flag and redirects back with a notice; others are refused.

Council review fixes (1.3.0):

- the flag is written once, when the request ends, however many hooks fire;
- deleting drafts, revisions, trashed or internal posts keeps the cache;
- comments (from the site or the REST API, edited, or permanently deleted
  through the "delete" status transition) purge only when approved and shown
  on a published public post; editor notes, reactions and order notes never do;
- price changes saved without a post update (REST API, code) and per-product
  sale schedules (WooCommerce 10.5+) purge for published products and
  published variations;
- stock going up purges in every display format (the quantity box is capped
  at the stock) unless backorders are allowed; quantities of zero or below are
  never shown; backorders that notify show "N left in stock" (stock block) in
  every format; get_data() is read only for a product save;
- WooCommerce attribute terms (pa_*) purge;
- a flag that cannot be written (open_basedir) prints nothing and the button
  reports the failure (in wp-admin, also when used on the site); the notice
  shows only in wp-admin and its parameter is removed from the address bar.

Each case runs the real plugin in a fresh `php -n` process, with WordPress and
WooCommerce replaced by small stubs. Skipped when `php` is not in PATH.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "assets" / "fastcgiclear.php"
PHP = shutil.which("php")

PRELUDE = r"""<?php
define('ABSPATH', '/');
$GLOBALS['_hooks'] = [];
function add_action($tag, $cb, $prio = 10, $args = 1) { $GLOBALS['_hooks'][$tag][] = [$cb, $args, $prio]; }
function add_filter($tag, $cb, $prio = 10, $args = 1) { $GLOBALS['_hooks'][$tag][] = [$cb, $args]; }
function apply_filters($tag, $v, ...$a) {
    foreach ($GLOBALS['_hooks'][$tag] ?? [] as [$cb, $n]) { $v = $cb(...array_slice(array_merge([$v], $a), 0, $n)); }
    return $v;
}
function do_action($tag, ...$a) {
    foreach ($GLOBALS['_hooks'][$tag] ?? [] as [$cb, $n]) { $cb(...array_slice($a, 0, $n)); }
}
$GLOBALS['_options'] = json_decode(getenv('WP_OPTIONS'), true) ?: [];
function get_option($k, $d = false) { return array_key_exists($k, $GLOBALS['_options']) ? $GLOBALS['_options'][$k] : $d; }
function wp_is_post_revision($p) { return false; }
function wp_is_post_autosave($p) { return false; }
$GLOBALS['_posts'] = []; $GLOBALS['_comments'] = []; $GLOBALS['_get_data_calls'] = 0;
function get_post($p) { return is_object($p) ? $p : ($GLOBALS['_posts'][$p] ?? null); }
function get_post_type($p) { $p = get_post($p); return $p ? $p->post_type : false; }
function get_post_status($p) { $p = get_post($p); return $p ? $p->post_status : false; }
function get_comment($id) { return $GLOBALS['_comments'][$id] ?? null; }
function taxonomy_is_product_attribute($t) { return 0 === strpos($t, 'pa_'); }
function network_admin_url($path = '') { return 'https://network.example.test/wp-admin/network/' . $path; }
function is_post_type_viewable($t) { return in_array($t, ['post', 'page', 'product', 'attachment'], true); }
function is_taxonomy_viewable($t) { return in_array($t, ['category', 'post_tag', 'product_cat', 'product_tag'], true); }
function current_user_can($cap) { return getenv('CAN') === '1' && $cap === 'manage_options'; }
function admin_url($path = '') { return 'https://example.test/wp-admin/' . $path; }
function wp_nonce_url($url, $action) { return $url . '&_wpnonce=N-' . $action; }
function check_admin_referer($action) { if (getenv('NONCE') !== $action) { wp_die('nonce', 403); } return 1; }
function wp_die($msg = '', $code = 500) { echo "DIE:$code\n"; exit; }
function wp_get_referer() { return getenv('REFERER') ?: false; }
function add_query_arg($k, $v, $url) { return $url . (strpos($url, '?') === false ? '?' : '&') . $k . '=' . $v; }
function wp_safe_redirect($url) { echo "REDIRECT:$url\n"; return true; }
function get_user_locale() { return getenv('LOCALE') ?: 'en_US'; }
function esc_html($t) { return htmlspecialchars($t, ENT_QUOTES); }
class FakePost {
    public $ID; public $post_type; public $post_status; public $post_parent;
    function __construct($t, $status = 'publish', $id = 0, $parent = 0) {
        $this->ID = $id; $this->post_type = $t; $this->post_status = $status; $this->post_parent = $parent;
        if ($id) { $GLOBALS['_posts'][$id] = $this; }
    }
}
class FakeComment {
    public $comment_ID; public $comment_post_ID; public $comment_approved; public $comment_type;
    function __construct($id, $post_id, $approved, $type = 'comment') {
        $this->comment_ID = $id; $this->comment_post_ID = $post_id; $this->comment_approved = $approved; $this->comment_type = $type;
        $GLOBALS['_comments'][$id] = $this;
    }
}
class FakeAdminBar { public $nodes = []; function add_node($n) { $this->nodes[] = $n; } }
if (getenv('WC_LOW') !== false && getenv('WC_LOW') !== '') {
    // WooCommerce declares the WC_Product type
    function wc_get_low_stock_amount(WC_Product $p) { return (int) getenv('WC_LOW'); }
}
class WC_Product {}
class FakeProduct extends WC_Product {
    public $id; public $qty; public $saved; public $managed; public $parent = 0; public $changes = []; public $backorders = 'no';
    function __construct($id, $qty, $managed = true) { $this->id = $id; $this->qty = $qty; $this->saved = $qty; $this->managed = $managed; }
    function get_id() { return $this->id; }
    function get_parent_id() { return $this->parent; }
    function get_stock_quantity() { return $this->qty; }
    function get_data() { $GLOBALS['_get_data_calls']++; return ['id' => $this->id, 'stock_quantity' => $this->saved]; }
    function get_changes() { return $this->changes; }
    function managing_stock() { return $this->managed; }
    function backorders_allowed() { return in_array($this->backorders, ['yes', 'notify'], true); }
    function backorders_require_notification() { return $this->managed && 'notify' === $this->backorders; }
    // wc_update_product_stock(): before hook, database update, object updated, after hook
    function order_changes_stock_to($new, $variation = false) {
        do_action($variation ? 'woocommerce_variation_before_set_stock' : 'woocommerce_product_before_set_stock', $this);
        $this->qty = $new; $this->saved = $new;
        do_action($variation ? 'woocommerce_variation_set_stock' : 'woocommerce_product_set_stock', $this);
    }
    // $product->set_stock_quantity($new); $product->save(): the object already holds the new value
    function save_with_stock($new) {
        $this->qty = $new; $this->changes = ['stock_quantity' => $new];
        do_action('woocommerce_product_before_set_stock', $this);
        $this->saved = $new; $this->changes = [];
        do_action('woocommerce_product_set_stock', $this);
    }
}
require getenv('PLUGIN');
"""


@unittest.skipUnless(PHP, "php required")
class PluginHarness(unittest.TestCase):
    """Runs the plugin in php -n with WordPress/WooCommerce stubs."""

    def run_php(self, code, options=None, low=None, env=None):
        return self.run_php_out(code, options=options, low=low, env=env)[0]

    def run_php_out(self, code, options=None, low=None, env=None, basedir=False):
        """Run code after the plugin; return (flag written, stdout). With
        basedir, PHP may only open the site folder (~/public_html) and the
        plugin, as with an open_basedir limited to the site."""
        home = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, home, True)
        site = home / "public_html"
        site.mkdir()
        script = site / "case.php"
        script.write_text(PRELUDE + code + "\n")
        run_env = dict(os.environ, HOME=str(home), PLUGIN=str(PLUGIN),
                       WP_OPTIONS=json.dumps(options or {}), WC_LOW="" if low is None else str(low),
                       CAN="", NONCE="", REFERER="", LOCALE="")
        run_env.update(env or {})
        ini = ["-d", "display_errors=stderr", "-d", "error_reporting=-1"]
        if basedir:
            ini += ["-d", f"open_basedir={site}{os.pathsep}{PLUGIN.parent.resolve()}"]
        r = subprocess.run([PHP, "-n", *ini, str(script)],
                           capture_output=True, text=True, env=run_env, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "", r.stderr)          # no notices or warnings
        flag = home / "clear.cache"
        if flag.exists():
            self.assertEqual(flag.read_text(), "cache=stale\n")
            return True, r.stdout
        return False, r.stdout

    def assertPurges(self, code, **kw):
        self.assertTrue(self.run_php(code, **kw), code)

    def assertKeeps(self, code, **kw):
        self.assertFalse(self.run_php(code, **kw), code)


@unittest.skipUnless(PHP, "php required")
class WooHookTests(PluginHarness):

    def test_lints(self):
        r = subprocess.run([PHP, "-n", "-l", str(PLUGIN)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_nothing_fired_nothing_written(self):
        self.assertKeeps("")

    def test_stock_status_changes_purge(self):
        p = "$p = new FakeProduct(7, 0);"
        self.assertPurges(p + "do_action('woocommerce_product_set_stock_status', 7, 'outofstock', $p);")
        self.assertPurges(p + "do_action('woocommerce_variation_set_stock_status', 7, 'instock', $p);")

    def test_variation_edits_and_scheduled_sales_purge(self):
        self.assertPurges("do_action('woocommerce_save_product_variation', 12, 0);")
        self.assertPurges("do_action('woocommerce_bulk_edit_variations', 'variable_regular_price', [], 11, [12]);")
        self.assertPurges("do_action('wc_after_products_starting_sales', [3, 4]);")
        self.assertPurges("do_action('wc_after_products_ending_sales', [3]);")

    def test_quantity_always_shown(self):
        for fmt in ({}, {"woocommerce_stock_format": ""}):
            self.assertPurges("(new FakeProduct(7, 5))->order_changes_stock_to(4);", options=fmt)
            self.assertPurges("(new FakeProduct(7, 5))->order_changes_stock_to(4, true);", options=fmt)

    def test_quantity_never_shown(self):
        opt = {"woocommerce_stock_format": "no_amount"}
        self.assertKeeps("(new FakeProduct(7, 5))->order_changes_stock_to(4);", options=opt)
        self.assertKeeps("(new FakeProduct(7, 5))->save_with_stock(4);", options=opt)

    def test_restock_purges_in_every_format(self):
        # the quantity box is capped at the stock even when the stock is hidden
        for fmt in ("no_amount", "low_amount", ""):
            opt = {"woocommerce_stock_format": fmt}
            self.assertPurges("(new FakeProduct(7, 2))->order_changes_stock_to(8);", options=opt, low=1)
            self.assertPurges("(new FakeProduct(7, 2))->order_changes_stock_to(8, true);", options=opt, low=1)
            self.assertPurges("(new FakeProduct(7, 2))->save_with_stock(8);", options=opt, low=1)
        self.assertKeeps("(new FakeProduct(7, null, false))->order_changes_stock_to(8);")
        # backorders allowed: the quantity box has no limit
        never = {"woocommerce_stock_format": "no_amount"}
        self.assertKeeps("$p = new FakeProduct(7, 2); $p->backorders = 'yes'; $p->order_changes_stock_to(8);", options=never)
        self.assertKeeps("$p = new FakeProduct(7, -2); $p->backorders = 'yes'; $p->order_changes_stock_to(-1);")
        # still none left: no quantity box
        self.assertKeeps("(new FakeProduct(7, -3))->order_changes_stock_to(-1);", options=never)

    def test_backorder_sales_below_zero_keep_the_cache(self):
        # the page says "Available on backorder" whatever the number
        for fmt in ("", "low_amount"):
            opt = {"woocommerce_stock_format": fmt}
            self.assertKeeps("$p = new FakeProduct(7, 0); $p->backorders = 'yes'; $p->order_changes_stock_to(-1);", options=opt, low=2)
            self.assertKeeps("$p = new FakeProduct(7, -1); $p->backorders = 'yes'; $p->order_changes_stock_to(-3);", options=opt, low=2)
            # the last item in stock: "1 left" disappears
            self.assertPurges("$p = new FakeProduct(7, 1); $p->backorders = 'yes'; $p->order_changes_stock_to(0);", options=opt, low=2)

    def test_backorders_that_notify_show_the_quantity_in_every_format(self):
        # Product Stock Indicator block: "N left in stock"
        for fmt in ("no_amount", "low_amount", ""):
            opt = {"woocommerce_stock_format": fmt}
            self.assertPurges("$p = new FakeProduct(7, 5); $p->backorders = 'notify'; $p->order_changes_stock_to(4);", options=opt, low=1)
        never = {"woocommerce_stock_format": "no_amount"}
        self.assertKeeps("$p = new FakeProduct(7, 5); $p->backorders = 'yes'; $p->order_changes_stock_to(4);", options=never)

    def test_numerically_equal_quantities_are_unchanged(self):
        self.assertKeeps("(new FakeProduct(7, '5.0'))->order_changes_stock_to(5);")

    def test_quantity_shown_only_when_low(self):
        opt = {"woocommerce_stock_format": "low_amount"}
        self.assertKeeps("(new FakeProduct(7, 10))->order_changes_stock_to(9);", options=opt, low=2)
        self.assertPurges("(new FakeProduct(7, 3))->order_changes_stock_to(2);", options=opt, low=2)
        self.assertPurges("(new FakeProduct(7, 2))->order_changes_stock_to(1);", options=opt, low=2)
        # restock hides "Only 2 left in stock"
        self.assertPurges("(new FakeProduct(7, 2))->order_changes_stock_to(50);", options=opt, low=2)
        # a sale from 2 hides nothing new but "Only 2 left" becomes "Only 1 left"
        self.assertKeeps("(new FakeProduct(7, 50))->order_changes_stock_to(10);", options=opt, low=2)

    def test_low_threshold_falls_back_to_the_store_option(self):
        opt = {"woocommerce_stock_format": "low_amount", "woocommerce_notify_low_stock_amount": 5}
        self.assertPurges("(new FakeProduct(7, 6))->order_changes_stock_to(5);", options=opt)
        self.assertKeeps("(new FakeProduct(7, 8))->order_changes_stock_to(7);", options=opt)
        # neither wc_get_low_stock_amount() nor the option: WooCommerce's default of 2
        only_format = {"woocommerce_stock_format": "low_amount"}
        self.assertKeeps("(new FakeProduct(7, 4))->order_changes_stock_to(3);", options=only_format)
        self.assertPurges("(new FakeProduct(7, 3))->order_changes_stock_to(2);", options=only_format)

    def test_product_save_reads_the_saved_quantity(self):
        opt = {"woocommerce_stock_format": "low_amount"}
        # REST/admin save from 3 to 2: the object already says 2 in the before hook
        self.assertPurges("(new FakeProduct(7, 3))->save_with_stock(2);", options=opt, low=2)
        self.assertKeeps("(new FakeProduct(7, 50))->save_with_stock(10);", options=opt, low=2)
        self.assertPurges("(new FakeProduct(7, 5))->save_with_stock(4);")

    def test_unchanged_or_unmanaged_stock_keeps_the_cache(self):
        self.assertKeeps("(new FakeProduct(7, 5))->order_changes_stock_to(5);")
        self.assertKeeps("(new FakeProduct(7, null, false))->order_changes_stock_to(null);")
        self.assertKeeps("$p = new FakeProduct(7, 5, false); $p->order_changes_stock_to(4);")

    def test_after_hook_without_before_hook(self):
        # WooCommerce before 4.9: the quantity before the change is unknown and
        # may have been at the low-stock threshold
        self.assertPurges("do_action('woocommerce_product_set_stock', new FakeProduct(7, 4));")
        opt = {"woocommerce_stock_format": "low_amount"}
        self.assertPurges("do_action('woocommerce_product_set_stock', new FakeProduct(7, 40));", options=opt, low=2)
        self.assertKeeps("do_action('woocommerce_product_set_stock', new FakeProduct(7, null, false));", options=opt, low=2)
        never = {"woocommerce_stock_format": "no_amount"}
        self.assertKeeps("do_action('woocommerce_product_set_stock', new FakeProduct(7, 4));", options=never)

    def test_product_data_read_only_for_a_product_save(self):
        # get_data() loads all the product's meta; orders do not need it
        show = "echo $GLOBALS['_get_data_calls'], \"\\n\";"
        for fmt in ("no_amount", "low_amount", ""):
            opt = {"woocommerce_stock_format": fmt}
            _, out = self.run_php_out("(new FakeProduct(7, 5))->order_changes_stock_to(4);" + show, options=opt)
            self.assertEqual(out.strip(), "0", fmt)
            _, out = self.run_php_out("(new FakeProduct(7, 5))->save_with_stock(4);" + show, options=opt)
            self.assertEqual(out.strip(), "1", fmt)

    def test_low_threshold_for_objects_that_are_not_wc_products(self):
        opt = {"woocommerce_stock_format": "low_amount", "woocommerce_notify_low_stock_amount": 5}
        cls = ("$p = new class { public $q = 3; function get_id() { return 7; }"
               " function get_stock_quantity() { return $this->q; } function managing_stock() { return true; } };")
        # wc_get_low_stock_amount() only takes a WC_Product: the store option is used
        self.assertPurges(cls + "do_action('woocommerce_product_before_set_stock', $p); $p->q = 2;"
                          "do_action('woocommerce_product_set_stock', $p);", options=opt, low=1)

    def test_price_changes_saved_without_a_post_update(self):
        hook = "do_action('woocommerce_product_object_updated_props', $p, {props});"
        prod = "new FakePost('product', '{st}', 7); $p = new FakeProduct(7, 5);"
        for props in ("['regular_price']", "['sale_price']", "['date_on_sale_from']", "['date_on_sale_to', 'sku']"):
            self.assertPurges(prod.format(st="publish") + hook.format(props=props))
        self.assertKeeps(prod.format(st="publish") + hook.format(props="['stock_quantity']"))
        self.assertKeeps(prod.format(st="publish") + hook.format(props="[]"))
        self.assertKeeps(prod.format(st="draft") + hook.format(props="['regular_price']"))
        # stock settings behind the quantity box and the stock message
        for props in ("['backorders', 'stock_quantity']", "['manage_stock']", "['low_stock_amount']"):
            self.assertPurges(prod.format(st="publish") + hook.format(props=props))
        var = ("new FakePost('product', '{parent}', 7); new FakePost('product_variation', '{st}', 8, 7);"
               "$p = new FakeProduct(8, 5); $p->parent = 7;")
        self.assertPurges(var.format(parent="publish", st="publish") + hook.format(props="['regular_price']"))
        self.assertKeeps(var.format(parent="publish", st="private") + hook.format(props="['regular_price']"))
        self.assertKeeps(var.format(parent="draft", st="publish") + hook.format(props="['regular_price']"))

    def test_per_product_scheduled_sales(self):
        # WooCommerce 10.5+ changes only the active price and writes _price
        # directly: updated_props stays empty, so the schedule hooks are used
        for hook in ("wc_product_start_scheduled_sale", "wc_product_end_scheduled_sale"):
            self.assertPurges(f"new FakePost('product', 'publish', 7); do_action('{hook}', 7);")
            self.assertKeeps(f"new FakePost('product', 'draft', 7); do_action('{hook}', 7);")
            self.assertPurges("new FakePost('product', 'publish', 7); new FakePost('product_variation', 'publish', 8, 7);"
                              f"do_action('{hook}', 8);")
            self.assertKeeps(f"do_action('{hook}', 404);")
        # after WooCommerce's own handler (priority 10)
        _, out = self.run_php_out("echo json_encode(array_merge("
                                  "array_column($GLOBALS['_hooks']['wc_product_start_scheduled_sale'], 2),"
                                  "array_column($GLOBALS['_hooks']['wc_product_end_scheduled_sale'], 2)));")
        priorities = json.loads(out)
        self.assertEqual(len(priorities), 2)
        self.assertTrue(all(prio > 10 for prio in priorities), out)

    def test_unexpected_argument_purges(self):
        self.assertPurges("do_action('woocommerce_product_set_stock', 7);")
        self.assertKeeps("do_action('woocommerce_product_before_set_stock', 7);")

    def test_before_values_do_not_leak_between_products(self):
        opt = {"woocommerce_stock_format": "low_amount"}
        code = ("$a = new FakeProduct(1, 2); $b = new FakeProduct(2, 10);"
                "do_action('woocommerce_product_before_set_stock', $a);"
                "$b->order_changes_stock_to(9);")
        self.assertKeeps(code, options=opt, low=2)

    def test_flag_written_once_when_the_request_ends(self):
        # nothing is written while the request runs
        purged, out = self.run_php_out(
            "do_action('woocommerce_save_product_variation', 12, 0);"
            "do_action('woocommerce_save_product_variation', 13, 1);"
            "echo file_exists(getenv('HOME') . '/clear.cache') ? 'early' : 'deferred', \"\\n\";")
        self.assertTrue(purged)
        self.assertEqual(out.strip(), "deferred")
        # one write: a shutdown function registered between two triggers runs
        # after the plugin's only write, so the file it removes stays removed
        self.assertKeeps(
            "do_action('woocommerce_save_product_variation', 12, 0);"
            "register_shutdown_function(function () { unlink(getenv('HOME') . '/clear.cache'); });"
            "do_action('woocommerce_save_product_variation', 13, 1);")

    def test_existing_hooks_still_purge(self):
        self.assertPurges("do_action('upgrader_process_complete', null, []);")
        self.assertPurges("do_action('wp_update_nav_menu', 3);")
        self.assertPurges("do_action('wp_delete_nav_menu', 3);")
        self.assertPurges("do_action('updated_option', 'blogname', 'a', 'b');")
        self.assertKeeps("do_action('updated_option', 'cron', [], []);")


@unittest.skipUnless(PHP, "php required")
class SiteChangeTests(PluginHarness):

    def test_site_editor_content_purges(self):
        for t in ("wp_template", "wp_template_part", "wp_global_styles", "wp_navigation", "wp_block"):
            self.assertPurges(f"do_action('transition_post_status', 'publish', 'publish', new FakePost('{t}'));")
            self.assertPurges(f"do_action('transition_post_status', 'trash', 'publish', new FakePost('{t}'));")
            self.assertKeeps(f"do_action('transition_post_status', 'draft', 'draft', new FakePost('{t}'));")

    def test_other_non_viewable_types_still_ignored(self):
        for t in ("shop_order", "product_variation", "revision", "customize_changeset", "wp_font_face"):
            self.assertKeeps(f"do_action('transition_post_status', 'publish', 'publish', new FakePost('{t}'));")
        self.assertPurges("do_action('transition_post_status', 'publish', 'draft', new FakePost('post'));")

    def test_variations_of_published_products(self):
        self.assertPurges("new FakePost('product', 'publish', 7);"
                          "do_action('transition_post_status', 'private', 'publish', new FakePost('product_variation', 'private', 8, 7));")
        self.assertKeeps("new FakePost('product', 'draft', 7);"
                         "do_action('transition_post_status', 'publish', 'publish', new FakePost('product_variation', 'publish', 8, 7));")

    def test_permanent_deletion(self):
        delete = "$p = new FakePost('{t}', '{st}', 9, {parent}); do_action('delete_post', 9, $p);"
        for t, st in (("post", "publish"), ("page", "publish"), ("wp_template", "publish"), ("attachment", "inherit")):
            self.assertPurges(delete.format(t=t, st=st, parent=0))
        for t, st in (("post", "draft"), ("post", "auto-draft"), ("post", "trash"), ("revision", "inherit"),
                      ("shop_order", "publish"), ("oembed_cache", "publish"), ("customize_changeset", "publish")):
            self.assertKeeps(delete.format(t=t, st=st, parent=0))
        self.assertPurges("new FakePost('product', 'publish', 7);" + delete.format(t="product_variation", st="publish", parent=7))
        # classic menu items (a menu deleted with wp_delete_nav_menu() deletes them)
        self.assertPurges(delete.format(t="nav_menu_item", st="publish", parent=0))
        self.assertKeeps(delete.format(t="nav_menu_item", st="draft", parent=0))
        # WordPress before 5.5 passes only the ID
        self.assertPurges("new FakePost('post', 'publish', 9); do_action('delete_post', 9);")
        self.assertKeeps("new FakePost('post', 'draft', 9); do_action('delete_post', 9);")
        self.assertKeeps("do_action('delete_post', 404);")

    def test_comments_on_published_public_posts(self):
        pub = "new FakePost('post', 'publish', 5); new FakePost('post', 'draft', 6); new FakePost('shop_order', 'wc-processing', 7);"
        # wp_insert_comment: the comment form (wp_new_comment) and the REST API
        self.assertPurges(pub + "do_action('wp_insert_comment', 1, new FakeComment(1, 5, '1'));")
        self.assertPurges(pub + "do_action('wp_insert_comment', 1, new FakeComment(1, 5, '1', 'review'));")
        self.assertKeeps(pub + "do_action('wp_insert_comment', 1, new FakeComment(1, 5, '0'));")
        self.assertKeeps(pub + "do_action('wp_insert_comment', 1, new FakeComment(1, 6, '1'));")
        self.assertKeeps(pub + "do_action('wp_insert_comment', 1, new FakeComment(1, 7, '1', 'order_note'));")
        self.assertKeeps(pub + "do_action('wp_insert_comment', 1, new FakeComment(1, 5, '1', 'note'));")
        self.assertKeeps(pub + "do_action('comment_post', 1, 1, ['comment_post_ID' => 5]);")   # not hooked
        self.assertKeeps(pub + "do_action('wp_insert_comment', 1, new FakeComment(1, 5, '1', 'reaction'));")
        # permanently deleted: wp_delete_comment() ends with the "delete" transition
        self.assertPurges(pub + "do_action('transition_comment_status', 'delete', 'approved', new FakeComment(1, 5, '1'));")
        self.assertKeeps(pub + "do_action('transition_comment_status', 'delete', 'trash', new FakeComment(1, 5, 'trash'));")
        self.assertKeeps(pub + "do_action('delete_comment', 1, new FakeComment(1, 5, '1'));")   # not hooked
        self.assertPurges(pub + "new FakeComment(1, 5, '1'); do_action('edit_comment', 1, []);")
        self.assertKeeps(pub + "new FakeComment(1, 5, '0'); do_action('edit_comment', 1, []);")
        self.assertKeeps(pub + "new FakeComment(1, 5, 'spam'); do_action('edit_comment', 1, []);")
        self.assertKeeps(pub + "new FakeComment(1, 7, '1'); do_action('edit_comment', 1, []);")
        self.assertPurges(pub + "do_action('transition_comment_status', 'approved', 'unapproved', new FakeComment(1, 5, '1'));")
        self.assertPurges(pub + "do_action('transition_comment_status', 'trash', 'approved', new FakeComment(1, 5, 'trash'));")
        self.assertKeeps(pub + "do_action('transition_comment_status', 'spam', 'unapproved', new FakeComment(1, 5, 'spam'));")
        # order notes and editor notes
        self.assertKeeps(pub + "do_action('transition_comment_status', 'approved', 'unapproved', new FakeComment(1, 7, '1'));")
        self.assertKeeps(pub + "do_action('transition_comment_status', 'approved', 'unapproved', new FakeComment(1, 5, '1', 'note'));")

    def test_widget_content_options_purge(self):
        for o in ("widget_block", "widget_text", "widget_nav_menu", "sidebars_widgets"):
            self.assertPurges(f"do_action('updated_option', '{o}', [], []);")
        for o in ("cron", "_transient_x", "my_widget_settings", "woocommerce_widget_x"):
            self.assertKeeps(f"do_action('updated_option', '{o}', [], []);")

    def test_public_term_changes_purge(self):
        for tax in ("category", "post_tag", "product_cat", "product_tag"):
            self.assertPurges(f"do_action('edited_term', 5, 6, '{tax}', []);")
            self.assertPurges(f"do_action('delete_term', 5, 6, '{tax}', null, []);")
        # WooCommerce attributes are shown in product pages though not public
        self.assertPurges("do_action('edited_term', 5, 6, 'pa_color', []);")
        for tax in ("nav_menu", "product_visibility", "product_type", "wp_theme"):
            self.assertKeeps(f"do_action('edited_term', 5, 6, '{tax}', []);")
            self.assertKeeps(f"do_action('delete_term', 5, 6, '{tax}', null, []);")

    def test_media_edit_and_elementor_purge(self):
        self.assertPurges("do_action('edit_attachment', 42);")
        self.assertPurges("do_action('elementor/core/files/clear_cache');")

    def test_toolbar_button_only_for_managers(self):
        code = ("$bar = new FakeAdminBar(); do_action('admin_bar_menu', $bar);"
                "echo json_encode($bar->nodes), \"\\n\";")
        purged, out = self.run_php_out(code, env={"CAN": "1"})
        self.assertFalse(purged)                      # showing the button clears nothing
        nodes = json.loads(out.strip())
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["id"], "fastcgiclear-purge")
        self.assertEqual(nodes[0]["title"], "Clear cache")
        self.assertIn("admin-post.php?action=fastcgiclear_purge", nodes[0]["href"])
        self.assertIn("_wpnonce=N-fastcgiclear_purge", nodes[0]["href"])
        for locale in ("ro_RO", "ro"):
            _, out = self.run_php_out(code, env={"CAN": "1", "LOCALE": locale})
            self.assertEqual(json.loads(out.strip())[0]["title"], "Golește cache-ul")
        _, out = self.run_php_out(code, env={"CAN": "1", "LOCALE": "roh"})   # Romansh
        self.assertEqual(json.loads(out.strip())[0]["title"], "Clear cache")
        _, out = self.run_php_out(code)                # no manage_options
        self.assertEqual(json.loads(out.strip()), [])

    def test_button_request_purges_and_redirects_back(self):
        code = "do_action('admin_post_fastcgiclear_purge'); echo \"NOT-REACHED\\n\";"
        ok = {"CAN": "1", "NONCE": "fastcgiclear_purge"}
        # on the site: back to the page, without a parameter that would bypass the cache
        purged, out = self.run_php_out(code, env=dict(ok, REFERER="https://example.test/shop/"))
        self.assertTrue(purged)
        self.assertIn("REDIRECT:https://example.test/shop/\n", out)
        self.assertNotIn("NOT-REACHED", out)
        # no referer: the dashboard, as a path (wp-admin may be on another host)
        purged, out = self.run_php_out(code, env=ok)
        self.assertTrue(purged)
        self.assertIn("REDIRECT:/wp-admin/?fastcgiclear_purged=1", out)
        purged, out = self.run_php_out(code, env=dict(ok, REFERER="https://example.test/wp-admin/edit.php"))
        self.assertIn("REDIRECT:https://example.test/wp-admin/edit.php?fastcgiclear_purged=1", out)
        for bare in ("/wp-admin", "https://example.test/wp-admin"):
            purged, out = self.run_php_out(code, env=dict(ok, REFERER=bare))
            self.assertIn(f"REDIRECT:{bare}?fastcgiclear_purged=1", out)
        purged, out = self.run_php_out(code, env=dict(ok, REFERER="/wp-admin?page=x"))
        self.assertIn("REDIRECT:/wp-admin?page=x&fastcgiclear_purged=1", out)
        # pages whose path merely starts with "wp-admin" are on the site
        for site_page in ("/wp-admin-guide/", "https://example.test/wp-admin-guide/"):
            purged, out = self.run_php_out(code, env=dict(ok, REFERER=site_page))
            self.assertIn(f"REDIRECT:{site_page}\n", out)
        purged, out = self.run_php_out(code, env=dict(ok, REFERER="https://network.example.test/wp-admin/network/sites.php"))
        self.assertIn("REDIRECT:https://network.example.test/wp-admin/network/sites.php?fastcgiclear_purged=1", out)
        # a validated relative referer (_wp_http_referer)
        purged, out = self.run_php_out(code, env=dict(ok, REFERER="/wp-admin/edit.php"))
        self.assertIn("REDIRECT:/wp-admin/edit.php?fastcgiclear_purged=1", out)
        purged, out = self.run_php_out(code, env=dict(ok, REFERER="/shop/"))
        self.assertIn("REDIRECT:/shop/\n", out)

    def test_unwritable_flag_is_silent_and_reported(self):
        # open_basedir limited to the site folder: the warning is suppressed
        purged, out = self.run_php_out("do_action('woocommerce_save_product_variation', 12, 0);", basedir=True)
        self.assertFalse(purged)
        purged, out = self.run_php_out("do_action('admin_post_fastcgiclear_purge');", basedir=True,
                                       env={"CAN": "1", "NONCE": "fastcgiclear_purge"})
        self.assertFalse(purged)
        self.assertIn("REDIRECT:/wp-admin/?fastcgiclear_purged=0", out)
        # used on the site: the failure is reported in wp-admin
        purged, out = self.run_php_out("do_action('admin_post_fastcgiclear_purge');", basedir=True,
                                       env={"CAN": "1", "NONCE": "fastcgiclear_purge",
                                            "REFERER": "https://example.test/shop/"})
        self.assertIn("REDIRECT:/wp-admin/?fastcgiclear_purged=0", out)

    def test_button_request_refused_without_rights_or_nonce(self):
        code = "do_action('admin_post_fastcgiclear_purge');"
        purged, out = self.run_php_out(code, env={"NONCE": "fastcgiclear_purge"})
        self.assertFalse(purged)
        self.assertIn("DIE:403", out)
        purged, out = self.run_php_out(code, env={"CAN": "1", "NONCE": "something_else"})
        self.assertFalse(purged)
        self.assertIn("DIE:403", out)

    def test_notice_after_the_button(self):
        code = "$_GET['fastcgiclear_purged'] = '1'; do_action('admin_notices');"
        purged, out = self.run_php_out(code, env={"CAN": "1"})
        self.assertFalse(purged)
        self.assertIn("will be cleared within a few seconds", out)
        _, out = self.run_php_out(code.replace("admin_notices", "network_admin_notices"), env={"CAN": "1"})
        self.assertIn("will be cleared within a few seconds", out)
        _, out = self.run_php_out(code.replace("'1'", "'0'"), env={"CAN": "1"})
        self.assertIn("notice-error", out)
        self.assertIn("could not be cleared", out)
        _, out = self.run_php_out(code.replace("'1'", "'x'"), env={"CAN": "1"})
        self.assertEqual(out, "")
        _, out = self.run_php_out("do_action('admin_notices');", env={"CAN": "1"})
        self.assertEqual(out, "")
        _, out = self.run_php_out(code)
        self.assertEqual(out, "")
        _, out = self.run_php_out("echo json_encode(apply_filters('removable_query_args', ['updated']));")
        self.assertEqual(json.loads(out), ["updated", "fastcgiclear_purged"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
