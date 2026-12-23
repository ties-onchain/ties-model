import base64
import unittest
import unittest.mock
from decimal import Decimal

import check
import soroban

# Spiko EUTBL contract instance on Stellar, ledger 65409872 (10 Nov 2026), from Soroban RPC getLedgerEntries
EUTBL = "CBGV2QFQBBGEQRUKUMCPO3SZOHDDYO6SCP5CH6TW7EALKVHCXTMWDDOF"
INSTANCE = "AAAABgAAAAAAAAABTV1AsAhMSEaKowT3bllxxjw70hP6I/p2+QC1VOK82WEAAAAUAAAAAQAAABMAAAAA9I8Q2cfTX8d4O14nV4vw52Tjow/yajvX2OV3WMF6nqgAAAABAAAABQAAAA8AAAAITUVUQURBVEEAAAARAAAAAQAAAAMAAAAPAAAACGRlY2ltYWxzAAAAAwAAAAUAAAAPAAAABG5hbWUAAAAOAAAAIlNwaWtvIEVVIFQtQmlsbHMgTW9uZXkgTWFya2V0IEZ1bmQAAAAAAA8AAAAGc3ltYm9sAAAAAAAOAAAABUVVVEJMAAAAAAAADwAAAARQRVJNAAAAEgAAAAFMdcZX6PuGBe1XMmZSaaHKif8GuZNIs6src/D6zZXWaQAAAA8AAAAGUkVERU1QAAAAAAASAAAAASuVa8SNTKNdcDEcp4IGRmWsKbwMruwNlMb90lfey2RSAAAAEAAAAAEAAAABAAAADwAAAAVPd25lcgAAAAAAABIAAAAAAAAAAHCIXCogfd6QO7TiicvRj01yP9KEQrfEmTtLhU/2CybHAAAAEAAAAAEAAAABAAAADwAAAAtUb3RhbFN1cHBseQAAAAAKAAAAAAAAAAAAABHngtstXw=="


class SorobanTest(unittest.TestCase):
    def test_reads_name_decimals_and_total_supply_from_instance_storage(self):
        def rpc(_url, method, params):
            self.assertEqual((method, params), ("getLedgerEntries", {"keys": [soroban.instance_key(EUTBL)]}))
            return {"entries": [{"xdr": INSTANCE}], "latestLedger": 65409872}
        self.assertEqual(soroban.read_soroban("u", EUTBL, rpc),
                         {"name": "Spiko EU T-Bills Money Market Fund", "supply": Decimal("196860305.19647"), "at": "ledger 65409872"})

    def test_the_entry_belongs_to_the_contract_we_asked_for(self):
        r = soroban.Reader(base64.b64decode(INSTANCE))
        r.int(">i"), r.int(">i")  # entry type, extension
        self.assertEqual(soroban.address(r), "C:" + soroban.contract_id(EUTBL).hex())

    def test_rejects_a_non_contract_address(self):
        with self.assertRaises(ValueError):
            soroban.contract_id("GBHNGLLIE3KWGKCHIKMHJ5HVZHYIK7WTBE4QF5PLAKL4CJGSEU7HZIW5")

    def test_missing_instance_and_truncated_xdr_raise(self):
        with self.assertRaises(ValueError):
            soroban.read_soroban("u", EUTBL, lambda *a: {"entries": [], "latestLedger": 1})
        with self.assertRaises(ValueError):
            soroban.instance_storage(INSTANCE[:200])


class StarknetTest(unittest.TestCase):
    def test_byte_array_name(self):
        felts = ["0x1", "0x5370696b6f20455520542d42696c6c73204d6f6e6579204d61726b65742046", "0x756e64", "0x3"]
        self.assertEqual(check.byte_array(felts), "Spiko EU T-Bills Money Market Fund")

    def test_supply_is_u256_low_high_at_one_block(self):
        blocks = []

        def rpc(_url, method, params):
            if method == "starknet_blockNumber":
                return 17759071
            blocks.append(params["block_id"])
            sel = params["request"]["entry_point_selector"]
            if sel == check.STARKNET_TOTAL_SUPPLY:
                return ["0x1bf3c4759", "0x1"]
            if sel == check.STARKNET_DECIMALS:
                return ["0x5"]
            return ["0x0", "0x4142", "0x2"]
        with unittest.mock.patch.object(check, "jsonrpc", rpc):
            out = check.read_starknet("u", "0xabc")
        self.assertEqual(out, {"name": "AB", "supply": Decimal((1 << 128) + 7503365977).scaleb(-5), "at": "block 17759071"})
        self.assertEqual(set(map(str, blocks)), {"{'block_number': 17759071}"})


# State Street Galaxy SWEEP contract instance (CB6PIAMD...ILW3): Soroban RPC getLedgerEntries on 23 Dec 2026,
# ledger 66141223 (same entry on rpc.lightsail.network, ledger 66141222). Instance storage uses the Galaxy layout:
# TokenName / TokenDecimals / TokenTotalSupply, plus vector keys such as ("MinInitialSubscriptionAmount", "Corporation").
SWEEP = ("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")


class SweepSorobanLayoutTest(unittest.TestCase):
    def test_vector_keys_are_frozen_so_sweep_storage_decodes(self):
        storage = soroban.instance_storage(SWEEP)
        self.assertEqual(storage[("MinInitialSubscriptionAmount", "Corporation")], 50000000000000)
        self.assertEqual(storage["TokenName"], "State Street Sweep Fund")

    def test_reads_token_name_decimals_and_total_supply_layout(self):
        def rpc(_url, method, params):
            self.assertEqual((method, params), ("getLedgerEntries", {"keys": [soroban.instance_key(
                "CB6PIAMD6VPZEI7CMS4PMN6RL5LBTRNAO2ICB7SFXATKKIETOWFZILW3")]}))
            return {"entries": [{"xdr": SWEEP}], "latestLedger": 66141223}
        self.assertEqual(soroban.read_soroban("u", "CB6PIAMD6VPZEI7CMS4PMN6RL5LBTRNAO2ICB7SFXATKKIETOWFZILW3", rpc),
                         {"name": "State Street Sweep Fund", "supply": Decimal("73848181.79059416"), "at": "ledger 66141223"})


if __name__ == "__main__":
    unittest.main()
