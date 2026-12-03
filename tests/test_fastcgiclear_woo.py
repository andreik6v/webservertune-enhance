#!/usr/bin/env python3
"""
Tests for the WooCommerce hooks in assets/fastcgiclear.php (the mu-plugin that
writes cache=stale to ~/clear.cache):

- stock status changes, variation edits and scheduled sales always purge;
- stock quantity changes purge only when visitors see the quantity (stock
  display format "always", "only when low" before or after the change), for
  both ways WooCommerce changes stock: wc_update_product_stock() (orders,
  refunds) and a product save (wp-admin, REST API), where the object already
  holds the new value when the "before" hook fires;
- the plugin's older hooks still purge.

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
function add_action($tag, $cb, $prio = 10, $args = 1) { $GLOBALS['_hooks'][$tag][] = [$cb, $args]; }
function do_action($tag, ...$a) {
    foreach ($GLOBALS['_hooks'][$tag] ?? [] as [$cb, $n]) { $cb(...array_slice($a, 0, $n)); }
}
$GLOBALS['_options'] = json_decode(getenv('WP_OPTIONS'), true) ?: [];
function get_option($k, $d = false) { return array_key_exists($k, $GLOBALS['_options']) ? $GLOBALS['_options'][$k] : $d; }
if (getenv('WC_LOW') !== false && getenv('WC_LOW') !== '') {
    function wc_get_low_stock_amount($p) { return (int) getenv('WC_LOW'); }
}
class FakeProduct {
    public $id; public $qty; public $saved; public $managed;
    function __construct($id, $qty, $managed = true) { $this->id = $id; $this->qty = $qty; $this->saved = $qty; $this->managed = $managed; }
    function get_id() { return $this->id; }
    function get_stock_quantity() { return $this->qty; }
    function get_data() { return ['id' => $this->id, 'stock_quantity' => $this->saved]; }
    function managing_stock() { return $this->managed; }
    // wc_update_product_stock(): before hook, database update, object updated, after hook
    function order_changes_stock_to($new, $variation = false) {
        do_action($variation ? 'woocommerce_variation_before_set_stock' : 'woocommerce_product_before_set_stock', $this);
        $this->qty = $new; $this->saved = $new;
        do_action($variation ? 'woocommerce_variation_set_stock' : 'woocommerce_product_set_stock', $this);
    }
    // $product->set_stock_quantity($new); $product->save(): the object already holds the new value
    function save_with_stock($new) {
        $this->qty = $new;
        do_action('woocommerce_product_before_set_stock', $this);
        $this->saved = $new;
        do_action('woocommerce_product_set_stock', $this);
    }
}
require getenv('PLUGIN');
"""


@unittest.skipUnless(PHP, "php required")
class WooHookTests(unittest.TestCase):

    def run_php(self, code, options=None, low=None):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        script = home / "case.php"
        script.write_text(PRELUDE + code + "\n")
        env = dict(os.environ, HOME=str(home), PLUGIN=str(PLUGIN),
                   WP_OPTIONS=json.dumps(options or {}), WC_LOW="" if low is None else str(low))
        r = subprocess.run([PHP, "-n", "-d", "display_errors=stderr", "-d", "error_reporting=-1", str(script)],
                           capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "", r.stderr)          # no notices or warnings
        flag = home / "clear.cache"
        if flag.exists():
            self.assertEqual(flag.read_text(), "cache=stale\n")
            return True
        return False

    def assertPurges(self, code, **kw):
        self.assertTrue(self.run_php(code, **kw), code)

    def assertKeeps(self, code, **kw):
        self.assertFalse(self.run_php(code, **kw), code)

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
        self.assertKeeps("(new FakeProduct(7, 5))->save_with_stock(50);", options=opt)

    def test_quantity_shown_only_when_low(self):
        opt = {"woocommerce_stock_format": "low_amount"}
        self.assertKeeps("(new FakeProduct(7, 10))->order_changes_stock_to(9);", options=opt, low=2)
        self.assertPurges("(new FakeProduct(7, 3))->order_changes_stock_to(2);", options=opt, low=2)
        self.assertPurges("(new FakeProduct(7, 2))->order_changes_stock_to(1);", options=opt, low=2)
        # restock hides "Only 2 left in stock"
        self.assertPurges("(new FakeProduct(7, 2))->order_changes_stock_to(50);", options=opt, low=2)
        self.assertKeeps("(new FakeProduct(7, 10))->order_changes_stock_to(50);", options=opt, low=2)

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
        # REST/admin save from 2 to 50: the object already says 50 in the before hook
        self.assertPurges("(new FakeProduct(7, 2))->save_with_stock(50);", options=opt, low=2)
        self.assertKeeps("(new FakeProduct(7, 10))->save_with_stock(50);", options=opt, low=2)
        self.assertPurges("(new FakeProduct(7, 5))->save_with_stock(4);")

    def test_unchanged_or_unmanaged_stock_keeps_the_cache(self):
        self.assertKeeps("(new FakeProduct(7, 5))->order_changes_stock_to(5);")
        self.assertKeeps("(new FakeProduct(7, null, false))->order_changes_stock_to(null);")
        self.assertKeeps("$p = new FakeProduct(7, 5, false); $p->order_changes_stock_to(4);")

    def test_after_hook_without_before_hook(self):
        self.assertPurges("do_action('woocommerce_product_set_stock', new FakeProduct(7, 4));")
        opt = {"woocommerce_stock_format": "low_amount"}
        self.assertKeeps("do_action('woocommerce_product_set_stock', new FakeProduct(7, 40));", options=opt, low=2)

    def test_unexpected_argument_purges(self):
        self.assertPurges("do_action('woocommerce_product_set_stock', 7);")
        self.assertKeeps("do_action('woocommerce_product_before_set_stock', 7);")

    def test_before_values_do_not_leak_between_products(self):
        opt = {"woocommerce_stock_format": "low_amount"}
        code = ("$a = new FakeProduct(1, 2); $b = new FakeProduct(2, 10);"
                "do_action('woocommerce_product_before_set_stock', $a);"
                "$b->order_changes_stock_to(50);")
        self.assertKeeps(code, options=opt, low=2)

    def test_existing_hooks_still_purge(self):
        self.assertPurges("do_action('upgrader_process_complete', null, []);")
        self.assertPurges("do_action('wp_update_nav_menu', 3);")
        self.assertPurges("do_action('updated_option', 'blogname', 'a', 'b');")
        self.assertKeeps("do_action('updated_option', 'cron', [], []);")


if __name__ == "__main__":
    unittest.main(verbosity=2)
