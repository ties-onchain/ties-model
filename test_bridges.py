import unittest
from decimal import Decimal as D

import bridges


class EscrowTest(unittest.TestCase):
    SUPPLIES = {"ethereum": D("1000"), "base": D("300"), "arbitrum": D("200")}

    def test_a_holder_sitting_on_other_chains_supply_is_flagged(self):
        flags = bridges.escrow_flags("ethereum", [("0xlock", D("500.4"), "")], self.SUPPLIES, D("1500"))
        self.assertEqual(flags[0]["matches"], ["arbitrum", "base"])
        self.assertIn("balance equals supply on arbitrum, base", flags[0]["why"])
        self.assertFalse(flags[0]["exact"])
        self.assertTrue(bridges.escrow_flags("ethereum", [("0xm", D("300.004"), "")], self.SUPPLIES, D("1500"))[0]["exact"])

    def test_ordinary_holders_and_small_ones_pass(self):
        holders = [("0xa", D("410"), ""), ("0xdust", D("2"), "SomeBridge")]
        self.assertEqual(bridges.escrow_flags("ethereum", holders, self.SUPPLIES, D("1500")), [])

    def test_a_bridge_named_contract_is_flagged_even_without_a_match(self):
        flags = bridges.escrow_flags("ethereum", [("0xb", D("77"), "OFTAdapter")], self.SUPPLIES, D("1500"))
        self.assertEqual(flags[0]["why"], "named OFTAdapter")

    def test_only_a_new_exact_match_alerts(self):
        f = {"chain": "ethereum", "holder": "0x1", "exact": True}
        old, same, more = {"funds": {"J": {"flags": [f]}}}, {"funds": {"J": {"flags": [f]}}}, {"funds": {"J": {"flags": [f, {**f, "holder": "0x2"}]}}}
        self.assertFalse(bridges.new_exact(old, same))
        self.assertEqual(bridges.new_exact(old, more), {("J", "ethereum", "0x2")})

    def test_fund_result_names_checked_and_skipped_chains(self):
        cfg = {"tokens": [{"chain": "ethereum", "kind": "evm"}, {"chain": "solana", "kind": "solana"}, {"chain": "base", "kind": "evm"}]}
        rows = [{"chain": "ethereum", "supply": "1000"}, {"chain": "solana", "supply": "300"}, {"chain": "base", "supply": "200"}]

        def down(_t):
            raise OSError("429")
        res = bridges.check_fund(cfg, rows, {("ethereum", "evm"): lambda _t: [("0xa", D("10"), "")], ("solana", "solana"): down})
        self.assertEqual(res["checked"], ["ethereum"])
        self.assertEqual(res["skipped"], ["solana: 429"])
        self.assertEqual(res["flags"], [])

    def test_a_source_that_is_down_keeps_its_flags_and_is_named_the_second_time(self):
        f, g = {"chain": "ethereum", "holder": "0x1", "exact": True}, {"chain": "stellar", "holder": "G1", "exact": False}
        down = {"skipped": ["ethereum: HTTP Error 403: Forbidden"], "flags": []}
        self.assertEqual(bridges.unread_flags({"flags": [f, g]}, down), [f])
        self.assertEqual(bridges.unread_flags({"flags": [f, g]}, {"skipped": []}), [])
        self.assertEqual(bridges.unread_flags(None, down), [])
        up, bad = {"funds": {"J": {"skipped": []}}}, {"funds": {"J": down, "NEW": down}}
        self.assertEqual(bridges.blind(up, bad), {})
        self.assertEqual(bridges.blind(bad, bad), {"ethereum": ["J", "NEW"]})

    def test_ethereum_holders_from_the_list_and_the_node(self):
        real = bridges.get, bridges.get_once, bridges.contract_name, bridges.time.sleep
        bridges.get = lambda url: {"holders": [{"address": "0xa", "rawBalance": "1500000", "share": 99.9}, {"address": "0xb", "rawBalance": "1", "share": 0}]}
        bridges.get_once = lambda url, payload: {"result": "0x6"}
        bridges.contract_name, bridges.time.sleep = lambda a: "Escrow", lambda s: None
        try:
            self.assertEqual(bridges.holders_ethereum({"address": "0xt", "rpcs": ["n"]}), [("0xa", D("1.5"), "Escrow"), ("0xb", D("0.000001"), "")])
            bridges.get = lambda url: {"holders": []}
            with self.assertRaises(OSError):
                bridges.holders_ethereum({"address": "0xt", "rpcs": ["n"]})
        finally:
            bridges.get, bridges.get_once, bridges.contract_name, bridges.time.sleep = real


if __name__ == "__main__":
    unittest.main()
