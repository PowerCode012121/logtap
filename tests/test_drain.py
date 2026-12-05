import unittest

from logtap.drain import DrainMiner, mask_message


class DrainMinerTests(unittest.TestCase):
    def test_mask_message_preserves_identifiers_and_masks_variables(self) -> None:
        tokens = mask_message(
            "2026-12-05T10:00:00Z Request 550e8400-e29b-41d4-a716-446655440000 from 10.1.2.3:8080 ptr=0x7ff0 len=42 /api/v1/orders"
        )
        joined = " ".join(tokens)
        self.assertIn("<TIME>", joined)
        self.assertIn("<UUID>", joined)
        self.assertIn("<IP>", joined)
        self.assertIn("<HEX>", joined)
        self.assertIn("<NUM>", joined)
        self.assertIn("/api/v1/orders", joined)

    def test_clustering_variable_tokens_and_tree_relocation(self) -> None:
        miner = DrainMiner(depth=4, sim_threshold=0.4)
        messages = [
            "User alice logged in from 10.0.1.15",
            "User bob logged in from 10.0.2.88",
            "User charlie logged in from 10.0.9.10",
            "Order 91024 failed validation for sku A10",
            "Order 91025 failed validation for sku B22",
            "Cache warmed 128 entries in 14ms",
        ]
        clusters = miner.add_all(messages)
        self.assertEqual(len(clusters), 3)
        self.assertEqual(clusters[0].count, 3)
        self.assertEqual(clusters[0].template, "User <*> logged in from <IP>")
        self.assertEqual(clusters[1].count, 2)
        self.assertEqual(clusters[1].template, "Order <NUM> failed validation for sku <*>")
        self.assertEqual(clusters[2].count, 1)


if __name__ == "__main__":
    unittest.main()
