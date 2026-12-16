import time
import unittest
from unittest.mock import patch

import routers.messages_routes as msg_routes


class TestMessagesConnectedAccountsFilter(unittest.TestCase):
    def test_disconnected_whatsapp_and_social_accounts_excluded_from_messages_modal(self):
        connected_only = [
            {
                "account_id": "wa_live_connected_1",
                "platform": "whatsapp",
                "account_name": "GlennBot Automations",
                "username": "+639170000001",
                "avatar_url": "",
            },
            {
                "account_id": "fb_live_connected_1",
                "platform": "facebook",
                "account_name": "GlennBot Automations",
                "username": "glennbot",
                "avatar_url": "",
            },
        ]

        fake_store = {
            "loaded": True,
            "last_synced": time.time(),
            "conversations": {
                "wa_live_connected_1_c1": {
                    "conv_key": "wa_live_connected_1_c1",
                    "conversation_id": "c1",
                    "account_id": "wa_live_connected_1",
                    "account_name": "GlennBot Automations",
                    "platform": "whatsapp",
                    "participant_name": "Active Client",
                    "updated_iso": "2026-12-16T10:00:00+08:00",
                    "is_read": False,
                    "unread_count": 1,
                    "messages": [{"id": "m1", "message": "Hello!"}],
                },
                # Disconnected WhatsApp #1 (legacy Glennard Tasico ID)
                "6af6210fb722435238788b8f_old1": {
                    "conv_key": "6af6210fb722435238788b8f_old1",
                    "conversation_id": "old1",
                    "account_id": "6af6210fb722435238788b8f",
                    "account_name": "Glennard Tasico",
                    "platform": "whatsapp",
                    "participant_name": "Old WA Contact",
                    "updated_iso": "2026-12-10T10:00:00+08:00",
                    "is_read": False,
                    "unread_count": 3,
                    "messages": [{"id": "m2", "message": "Old WA message"}],
                },
                # Disconnected WhatsApp #2 (Glennard Roa Tasico, even with portfolio_live_dm flag)
                "wa_disconnected_2_wa_live_99": {
                    "conv_key": "wa_disconnected_2_wa_live_99",
                    "conversation_id": "wa_live_99",
                    "account_id": "wa_disconnected_2",
                    "account_name": "Glennard Roa Tasico",
                    "platform": "whatsapp",
                    "is_portfolio_live_dm": True,
                    "participant_name": "Old Portfolio WA",
                    "updated_iso": "2026-12-09T10:00:00+08:00",
                    "is_read": False,
                    "unread_count": 2,
                    "messages": [{"id": "m3", "message": "Old portfolio WA"}],
                },
                # Disconnected Facebook Page
                "fb_disconnected_old_c9": {
                    "conv_key": "fb_disconnected_old_c9",
                    "conversation_id": "c9",
                    "account_id": "fb_disconnected_old",
                    "account_name": "Old FB Page",
                    "platform": "facebook",
                    "participant_name": "Old FB User",
                    "updated_iso": "2026-12-08T10:00:00+08:00",
                    "is_read": False,
                    "unread_count": 1,
                    "messages": [{"id": "m4", "message": "Old FB"}],
                },
            },
        }

        with (
            patch.dict(msg_routes.CLOUDINARY_MESSAGES_STORE, fake_store, clear=True),
            patch.object(msg_routes, "refresh_connected_accounts_cache", return_value=connected_only),
            patch.object(msg_routes, "deduplicate_and_merge_conversations_store", return_value=False),
            patch.object(msg_routes, "_get_cached_seen_messages_map", return_value={}),
        ):
            res = msg_routes.get_inbox_conversations(force=False, account_id="all", platform="all")

        self.assertEqual(res["status"], "success")
        page_ids = [p["account_id"] for p in res["connected_pages"]]
        self.assertEqual(page_ids, ["wa_live_connected_1", "fb_live_connected_1"])
        self.assertNotIn("6af6210fb722435238788b8f", page_ids)
        self.assertNotIn("wa_disconnected_2", page_ids)
        self.assertNotIn("fb_disconnected_old", page_ids)

        conv_ids = [c["conversation_id"] for c in res["conversations"]]
        self.assertEqual(conv_ids, ["c1"])
        self.assertEqual(res["total_unread"], 1)


if __name__ == "__main__":
    unittest.main()
