from pathlib import Path
import tempfile
import json
import io
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from unittest import mock

import check

TOKEN = {"chain": "x", "class": "BUIDL", "kind": "fake", "address": "0xAbC", "rpcs": ["https://a.io/rpc", "https://b.io/rpc"]}


def readers(by_host):
    def read(url, _address):
        result = by_host[url.split("/")[2]]
        if isinstance(result, Exception):
            raise result
        return result
    return {"fake": read}


def ok(supply, name="BlackRock USD Institutional Digital Liquidity Fund"):
    return {"name": name, "supply": Decimal(supply), "at": "block 1"}


class SameHeightTest(unittest.TestCase):
    """Both providers read at the lower of their two finalized heads, so agreement means the same block."""
    def setup(self, fail_pinned_on=None):
        seen = []

        def read(url, _address, height=None):
            host = url.split("/")[2]
            seen.append((host, height))
            if height is not None and host == fail_pinned_on:
                raise OSError("state not available")
            return {"name": "BlackRock", "supply": Decimal("5"), "at": f"block {height or 'own'}"}
        heads = {"fake": lambda url: {"a.io": 120, "b.io": 117}[url.split("/")[2]]}
        row = check.check_token(TOKEN, ["BlackRock"], {"fake": read}, sleep=lambda _s: None, heads=heads)
        return row, seen

    def test_both_read_at_the_lower_head(self):
        row, seen = self.setup()
        self.assertEqual(seen, [("a.io", 117), ("b.io", 117)])
        self.assertTrue(row["same_height"])
        self.assertEqual(row["status"], "ok")

    def test_a_node_that_cannot_serve_the_height_falls_back_and_says_so(self):
        row, _ = self.setup(fail_pinned_on="b.io")
        self.assertEqual(row["status"], "ok")
        self.assertFalse(row["same_height"])
        self.assertTrue(row["reads"][1]["unpinned"])

    def test_chains_without_history_are_not_pinned(self):
        row = check.check_token(TOKEN, ["BlackRock"], readers({"a.io": ok("1"), "b.io": ok("1")}), sleep=lambda _s: None, heads={})
        self.assertFalse(row["same_height"])


class CheckTokenTest(unittest.TestCase):
    def run_check(self, a, b):
        return check.check_token(TOKEN, ["BlackRock"], readers({"a.io": a, "b.io": b}), sleep=lambda _s: None)

    def test_rate_limited_provider_is_retried(self):
        calls = []

        def flaky(url, _address):
            calls.append(url)
            if url.startswith("https://b.io") and calls.count(url) < 3:
                raise OSError("429")
            return ok("100")
        row = check.check_token(TOKEN, ["BlackRock"], {"fake": flaky}, sleep=lambda _s: None)
        self.assertEqual(row["status"], "ok")

    def test_two_providers_agree(self):
        row = self.run_check(ok("100.00"), ok("100.00"))
        self.assertEqual((row["status"], row["supply"]), ("ok", Decimal("100.00")))

    def test_providers_disagree_beyond_a_cent(self):
        self.assertEqual(self.run_check(ok("100.00"), ok("100.02"))["status"], "providers disagree")

    def test_one_provider_down_is_flagged_not_hidden(self):
        row = self.run_check(ok("100"), OSError("429"))
        self.assertEqual(row["status"], "single provider")
        self.assertEqual(len(row["errors"]), 1)

    def test_both_down_reports_unreadable(self):
        row = self.run_check(OSError("403"), OSError("429"))
        self.assertEqual((row["status"], row["supply"]), ("unreadable", None))

    def test_wrong_contract_is_caught_by_name(self):
        self.assertEqual(self.run_check(ok("5", "Fake Coin"), ok("5", "Fake Coin"))["status"], "name mismatch")

    def test_any_accepted_name_passes(self):
        row = check.check_token(TOKEN, ["Franklin", "BENJI"], readers({"a.io": ok("1", "BENJI"), "b.io": ok("1", "Franklin OnChain")}), sleep=lambda _s: None)
        self.assertEqual(row["status"], "ok")


class TokenNameOverrideTest(unittest.TestCase):
    def test_token_level_names_replace_the_funds(self):
        token = {**TOKEN, "expect_name": [""]}  # a legacy SPL mint carries no on-chain name
        row = check.check_token(token, ["Ondo"], readers({"a.io": ok("7", ""), "b.io": ok("7", "")}), sleep=lambda _s: None)
        self.assertEqual(row["status"], "ok")

    def test_fund_names_still_apply_without_override(self):
        row = check.check_token(TOKEN, ["Ondo"], readers({"a.io": ok("7", ""), "b.io": ok("7", "")}), sleep=lambda _s: None)
        self.assertEqual(row["status"], "name mismatch")


class NewReadersTest(unittest.TestCase):
    def test_aptos_coin_scales_by_decimals_and_pins_one_version(self):
        urls = []

        def fake(url, payload=None):
            urls.append(url)
            if payload is None:
                return {"ledger_version": "42"}
            return {"supply": [{"vec": ["1683253542"]}], "decimals": [6], "name": ["Ondo US Dollar Yield"]}[payload["function"].split("::")[-1]]
        with mock.patch.object(check, "http_json", side_effect=fake):
            r = check.read_aptos_coin("https://x/v1", "0xcf::usdy::USDY")
        self.assertEqual((r["supply"], r["name"]), (Decimal("1683.253542"), "Ondo US Dollar Yield"))
        self.assertTrue(all("ledger_version=42" in u for u in urls[1:]))

    def test_sui_reads_supply_and_checkpoint_from_one_query(self):
        resp = {"data": {"checkpoint": {"sequenceNumber": 7}, "coinMetadata": {"decimals": 6, "name": "Ondo US Dollar Yield", "supply": "12122664157396"}}}
        with mock.patch.object(check, "http_json", return_value=resp) as m:
            r = check.read_sui("https://g/graphql", "0x96::usdy::USDY")
        self.assertEqual((r["supply"], r["at"]), (Decimal("12122664.157396"), "checkpoint 7"))
        self.assertEqual(m.call_count, 1)

    def test_cosmos_uses_the_largest_exponent(self):
        meta = {"metadata": {"name": "Ondo US Dollar Yield", "denom_units": [{"denom": "ausdy", "exponent": 0}, {"denom": "usdy", "exponent": 18}]}}
        supply = {"amount": {"denom": "ausdy", "amount": "62531369928814821270000"}}
        with mock.patch.object(check, "http_json", side_effect=[meta, supply]):
            r = check.read_cosmos("https://n", "ausdy")
        self.assertEqual(r["supply"], Decimal("62531.36992881482127"))


class StellarTest(unittest.TestCase):
    def test_supply_counts_every_auth_state_and_parked_amounts(self):
        asset = {"balances": {"authorized": "100.0000001", "authorized_to_maintain_liabilities": "1", "unauthorized": "25.0697887"},
                 "claimable_balances_amount": "2", "liquidity_pools_amount": "0", "contracts_amount": "3"}
        self.assertEqual(check.stellar_supply(asset), Decimal("131.0697888"))


class AbiTest(unittest.TestCase):
    def test_decodes_abi_string(self):
        word = lambda n: n.to_bytes(32, "big").hex()
        data = "0x" + word(32) + word(5) + b"BUIDL".hex().ljust(64, "0")
        self.assertEqual(check.abi_string(data), "BUIDL")


class ReportTest(unittest.TestCase):
    def test_report_totals_ignore_unreadable_rows(self):
        rows = [{"chain": "a", "class": "B", "supply": Decimal("3"), "status": "ok"}, {"chain": "b", "class": "B", "supply": None, "status": "unreadable"}]
        self.assertIn("| **Total** | | **3.00** | |", check.report("BUIDL", rows, "t"))

    def test_help_and_unknown_funds_answer_without_reading_any_chain(self):
        with mock.patch.object(check, "run_fund", side_effect=AssertionError("read a chain")):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(check.main("--help"), 0)
            self.assertIn("Usage: python3 check.py", out.getvalue())
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(check.main("NOPE"), 2)
            self.assertIn("unknown fund NOPE", err.getvalue())

    def test_fund_without_rwa_page_skips_rwa_xyz(self):
        token = {"chain": "stellar", "class": "eBENJI", "address": "eBENJI-G1"}
        row = {**token, "supply": Decimal("40"), "status": "ok"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(check, "HERE", Path(tmp)), \
                mock.patch.object(check, "check_token", return_value=row), mock.patch.object(check.time, "sleep"), \
                mock.patch.object(check, "rwa", mock.Mock(annotate=mock.Mock(side_effect=AssertionError("asked rwa.xyz")))), \
                redirect_stdout(io.StringIO()) as out:  # whole module mocked: the public ties-model copy ships without rwa.py
            self.assertTrue(check.run_fund("EBENJI", {"tokens": [token], "expect_name": ["x"], "rwa_slug": None}, "t"))
            self.assertNotIn("rwa_updated", json.loads((Path(tmp) / "snapshots" / "EBENJI-t.json").read_text()))
        self.assertIn("| **Total** | | **40.00** | |", out.getvalue())

    def test_euro_fund_classes_are_franklin_stellar_and_one_carries_events(self):
        cfg = json.loads((check.HERE / "funds.json").read_text())["EBENJI"]
        issuers = {t["address"].split("-")[1] for t in cfg["tokens"]}
        self.assertEqual(issuers, {"GAVR3ZZLHUZQ4LYHFTCDV22CANZNMSQPSZISQXCWADAZPKTHMEPS2BFC", "GDIMV4BQ5YJAG3L3ITUWZUSPCI44Q4KDMKFCKH4ZX652ZJU2DLH7KR74"})
        self.assertEqual(cfg["expect_name"], ["franklintempleton.com"])
        self.assertEqual([t.get("events", True) for t in cfg["tokens"]], [True, False])
        self.assertIsNone(cfg["rwa_slug"])

if __name__ == "__main__":
    unittest.main()


class XrplNearTest(unittest.TestCase):
    def test_xrpl_reads_issuer_obligations_at_one_ledger(self):
        calls = []

        def rpc(_url, method, params):
            calls.append((method, params[0]["ledger_index"]))
            if method == "gateway_balances":
                return {"ledger_index": 7, "obligations": {"4F55534700000000000000000000000000000000": "1584220.17"}}
            return {"account_data": {"Domain": "6F6E646F2E66696E616E6365"}}
        with mock.patch.object(check, "jsonrpc", rpc):
            out = check.read_xrpl("https://x.io", "OUSG-rIssuer")
        self.assertEqual((out["name"], out["supply"]), ("OUSG (ondo.finance)", Decimal("1584220.17")))
        self.assertEqual(calls, [("gateway_balances", "validated"), ("account_info", 7)])

    def test_xrpl_three_letter_code_and_nothing_issued(self):
        self.assertEqual(check.xrpl_currency("USD"), "USD")
        with mock.patch.object(check, "jsonrpc", lambda _u, m, _p: {"ledger_index": 1} if m == "gateway_balances" else {"account_data": {}}):
            self.assertEqual(check.read_xrpl("https://x.io", "USD-rIssuer")["supply"], Decimal(0))

    def test_xrpl_mpt_scales_outstanding_and_names_from_metadata(self):
        meta = '{"t": "sgBENJI", "in": "Franklin Templeton Investments"}'.encode().hex().upper()
        seen = []

        def rpc(_url, method, params):
            seen.append((method, params[0]["ledger_index"]))
            return {"ledger_index": 9, "node": {"OutstandingAmount": "1946177954184529", "AssetScale": 7, "MPTokenMetadata": meta}}
        with mock.patch.object(check, "jsonrpc", rpc):
            out = check.read_xrpl_mpt("https://x.io", "064E", height=9)
        self.assertEqual(out["supply"], Decimal("194617795.4184529"))
        self.assertEqual(out["name"], "sgBENJI (Franklin Templeton Investments)")
        self.assertEqual(seen, [("ledger_entry", 9)])

    def test_xrpl_mpt_without_metadata_fails_the_name_check(self):
        with mock.patch.object(check, "jsonrpc", lambda *_: {"ledger_index": 1, "node": {"OutstandingAmount": "5"}}):
            out = check.read_xrpl_mpt("https://x.io", "064E")
        self.assertEqual((out["supply"], out["name"]), (Decimal(5), "? ()"))
        self.assertIn("xrpl_mpt", check.HEADS)

    def test_near_scales_by_decimals_and_pins_the_block(self):
        refs = []

        def rpc(_url, _method, params):
            refs.append(params.get("block_id", params.get("finality")))
            if params["method_name"] == "ft_total_supply":
                return {"result": list(b'"123456789"'), "block_height": 42}
            return {"result": list(b'{"name": "US Yield Coin", "decimals": 6}')}
        with mock.patch.object(check, "jsonrpc", rpc):
            out = check.read_near("https://n.io", "usyc.near")
        self.assertEqual((out["supply"], refs), (Decimal("123.456789"), ["final", 42]))


class KeyedProviderTest(unittest.TestCase):
    def test_tatum_gets_its_key_only_when_set(self):
        seen = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"{}"
        with mock.patch.object(check.urllib.request, "urlopen", lambda req, timeout: seen.append(dict(req.header_items())) or Resp()):
            with mock.patch.dict(check.os.environ, {"TATUM_API_KEY": "t-1"}):
                check.http_json("https://solana-mainnet.gateway.tatum.io", {"a": 1})
                check.http_json("https://api.mainnet-beta.solana.com", {"a": 1})
            with mock.patch.dict(check.os.environ, {}, clear=True):
                check.http_json("https://solana-mainnet.gateway.tatum.io", {"a": 1})
        self.assertEqual([h.get("X-api-key") for h in seen], ["t-1", None, None])


class EvmFinalizedFallbackTest(unittest.TestCase):
    """Oasis Sapphire and Rootstock reject eth_getBlockByNumber("finalized"): read 100 blocks behind the latest head."""
    def test_oasis_malformed_finalized_falls_back_to_latest_minus_100(self):
        # sapphire.oasis.io, 23 Dec 2026: finalized -> {'code': -32000, 'message': 'malformed blocknumber'}, latest 0x1069905
        def rpc(_url, method, params):
            self.assertEqual(method, "eth_getBlockByNumber")
            if params[0] == "finalized":
                raise RuntimeError("eth_getBlockByNumber: {'code': -32000, 'message': 'malformed blocknumber'}")
            return {"number": "0x1069905"}
        with mock.patch.object(check, "jsonrpc", rpc):
            self.assertEqual(check.evm_head("https://sapphire.oasis.io"), 0x1069905 - 100)

    def test_rootstock_http_400_on_finalized_falls_back_to_latest_minus_100(self):
        # public-node.rsk.co, 23 Dec 2026: HTTP 400 {'code': -32602, 'message': 'invalid blocknumber finalized'}, latest 0x9143a9
        def rpc(url, method, params):
            if params[0] == "finalized":
                raise urllib.error.HTTPError(url, 400, "Bad Request", {}, None)
            return {"number": "0x9143a9"}
        with mock.patch.object(check, "jsonrpc", rpc):
            self.assertEqual(check.evm_head("https://public-node.rsk.co"), 0x9143a9 - 100)

    def test_both_nodes_are_pinned_to_the_lower_fallback_head(self):
        heads = {"a.io": 0x1069905, "b.io": 0x1069906}
        supply = 260923297418700200000  # 260.9232974187002 mTBILL at 18 decimals (Oasis Sapphire, 22 Dec 2026)

        def word(n):
            return n.to_bytes(32, "big").hex()

        name = "Midas US Treasury Bill Token".encode().hex().ljust(64, "0")

        def rpc(url, method, params):
            if method == "eth_getBlockByNumber":
                if params[0] == "finalized":
                    raise RuntimeError("eth_getBlockByNumber: {'code': -32000, 'message': 'malformed blocknumber'}")
                return {"number": hex(heads[url.split("/")[2]])}
            self.assertEqual(params[1], hex(min(heads.values()) - 100))
            data = params[0]["data"]
            if data == check.NAME:
                return "0x" + word(32) + word(len(name) // 2) + name
            return "0x" + word(18 if data == check.DECIMALS else supply)

        token = {"chain": "oasis", "class": "mTBILL", "kind": "evm", "address": "0xdd629e5241cbc5919847783e6c96b2de4754e438",
                 "rpcs": ["https://a.io/rpc", "https://b.io/rpc"]}
        with mock.patch.object(check, "jsonrpc", rpc):
            row = check.check_token(token, ["Midas"], sleep=lambda _s: None)
        self.assertEqual((row["status"], row["supply"]), ("ok", Decimal("260.9232974187002")))
        self.assertTrue(row["same_height"])
        self.assertEqual([r["at"] for r in row["reads"]], [f"block {min(heads.values()) - 100}"] * 2)


class XrplScaleTest(unittest.TestCase):
    def test_token_scale_divides_obligations_1000_units_per_tbill(self):
        # gateway_balances on xrplcluster.com and s1.ripple.com, validated ledger 109175889: 9,890,971,837.514543 raw TBL
        ledger = 109175889

        def rpc(_url, method, params):
            if method == "ledger":
                return {"ledger_index": ledger}
            if method == "gateway_balances":
                return {"ledger_index": ledger, "obligations": {"TBL": "9890971837.514543"}}
            return {"account_data": {"Domain": "6F70656E6564656E2E636F6D"}}  # openeden.com

        token = {"chain": "xrpl", "class": "TBILL", "kind": "xrpl", "address": "TBL-rJNE2NNz83GJYtWVLwMvchDWEon3huWnFn",
                 "rpcs": ["https://xrplcluster.com", "https://s1.ripple.com:51234"], "expect_name": ["TBL (openeden.com)"], "scale": 1000}
        with mock.patch.object(check, "jsonrpc", rpc):
            row = check.check_token(token, ["OpenEden T-Bills"], sleep=lambda _s: None)
        self.assertEqual((row["status"], row["supply"], row["same_height"]), ("ok", Decimal("9890971.837514543"), True))
        self.assertEqual(row["reads"][0]["name"], "TBL (openeden.com)")
