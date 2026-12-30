import unittest


class InboxAttachmentDedupTests(unittest.TestCase):
    def test_deduplicates_api_sent_attachment_and_zernio_echo_placeholder(self):
        from routers.messages_routes import _are_messages_duplicate, _deduplicate_messages_list

        echo_msg = {
            "id": "aWdfZAG1faW1hZ2VfOTk5",
            "platform_message_id": "aWdfZAG1faW1hZ2VfOTk5",
            "is_own": True,
            "message": "[Media Attachment]",
            "attachments": [{"type": "media", "url": "https://lookaside.fbsbx.com/ig_messaging_cdn/?id=1"}],
            "created_iso": "2026-12-30T14:30:02+08:00",
            "display_time": "Dec 30, 2026 • 02:30 PM",
        }
        api_sent_msg = {
            "id": "msg_1767076201000_ab12cd",
            "platform_message_id": "msg_1767076201000_ab12cd",
            "is_own": True,
            "message": "",
            "attachments": [{"type": "image", "url": "https://res.cloudinary.com/demo/image/upload/v1/onepiece.jpg"}],
            "created_iso": "2026-12-30T14:30:01+08:00",
            "display_time": "Dec 30, 2026 • 02:30 PM",
        }

        self.assertTrue(_are_messages_duplicate(api_sent_msg, echo_msg))
        merged = _deduplicate_messages_list([api_sent_msg, echo_msg])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["id"], "aWdfZAG1faW1hZ2VfOTk5")
        self.assertEqual(merged[0]["message"], "")
        self.assertEqual(len(merged[0]["attachments"]), 1)

    def test_deduplicates_zernio_send_id_vs_meta_echo_id_when_cloudinary_vs_meta_cdn(self):
        from routers.messages_routes import _deduplicate_messages_list

        # Even when Zernio send returned a non-msg_ ID that differs from Instagram's webhook mid
        api_sent_msg = {
            "id": "6953a1b2c3d4e5f6a7b8c9d0",
            "platform_message_id": "6953a1b2c3d4e5f6a7b8c9d0",
            "is_own": True,
            "message": "",
            "attachments": [{"type": "image", "url": "https://res.cloudinary.com/demo/image/upload/v1/file.jpg"}],
            "created_iso": "2026-12-30T14:30:01+08:00",
            "display_time": "Dec 30, 2026 • 02:30 PM",
        }
        echo_msg = {
            "id": "aWdf_meta_real_mid",
            "platform_message_id": "aWdf_meta_real_mid",
            "is_own": True,
            "message": "[Media Attachment]",
            "attachments": [{"type": "media", "url": "https://scontent.xx.fbcdn.net/v/t1/file.jpg?oh=abc"}],
            "created_iso": "2026-12-30T14:30:03+08:00",
            "display_time": "Dec 30, 2026 • 02:30 PM",
        }

        merged = _deduplicate_messages_list([api_sent_msg, echo_msg])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["message"], "")

    def test_preserves_two_separate_consecutive_photo_sends(self):
        from routers.messages_routes import _are_messages_duplicate, _deduplicate_messages_list

        p1 = {
            "id": "aWdf_img_1",
            "platform_message_id": "aWdf_img_1",
            "is_own": True,
            "message": "[Media Attachment]",
            "attachments": [{"type": "media", "url": "https://lookaside.fbsbx.com/ig_messaging_cdn/1.jpg"}],
            "created_iso": "2026-12-30T14:30:05+08:00",
            "display_time": "Dec 30, 2026 • 02:30 PM",
        }
        p2 = {
            "id": "aWdf_img_2",
            "platform_message_id": "aWdf_img_2",
            "is_own": True,
            "message": "[Media Attachment]",
            "attachments": [{"type": "media", "url": "https://lookaside.fbsbx.com/ig_messaging_cdn/2.jpg"}],
            "created_iso": "2026-12-30T14:30:22+08:00",
            "display_time": "Dec 30, 2026 • 02:30 PM",
        }

        self.assertFalse(_are_messages_duplicate(p1, p2))
        self.assertEqual(len(_deduplicate_messages_list([p1, p2])), 2)


if __name__ == "__main__":
    unittest.main()
