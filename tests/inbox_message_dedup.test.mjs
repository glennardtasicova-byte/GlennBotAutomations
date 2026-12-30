import test from 'node:test';
import assert from 'node:assert/strict';
import '../static/js/inbox_message_dedup.js';

const {
  areChatMessagesDuplicate,
  deduplicateChatMessages,
  getCleanDisplayMessageText,
} = globalThis.GlennBotInboxDedup;

test('merges local API-sent attachment with Instagram webhook echo ([Media Attachment]) into 1 clean bubble', () => {
  const webhookEcho = {
    id: 'aWdfZAG1faW1hZ2VfMTIz',
    platform_message_id: 'aWdfZAG1faW1hZ2VfMTIz',
    is_own: true,
    message: '[Media Attachment]',
    attachments: [{ type: 'media', url: 'https://lookaside.fbsbx.com/ig_messaging_cdn/?asset_id=999' }],
    created_iso: '2026-12-30T14:30:02+08:00',
    display_time: 'Dec 30, 2026 • 02:30 PM',
  };
  const apiSentCopy = {
    id: 'msg_1767076201000_ab12cd',
    platform_message_id: 'msg_1767076201000_ab12cd',
    is_own: true,
    message: '',
    attachments: [{ type: 'image', url: 'https://res.cloudinary.com/demo/image/upload/v1/onepiece.jpg' }],
    created_iso: '2026-12-30T14:30:01+08:00',
    display_time: 'Dec 30, 2026 • 02:30 PM',
  };

  assert.equal(areChatMessagesDuplicate(webhookEcho, apiSentCopy), true);
  const merged = deduplicateChatMessages([webhookEcho, apiSentCopy]);
  assert.equal(merged.length, 1);
  assert.equal(merged[0].id, 'aWdfZAG1faW1hZ2VfMTIz');
  assert.equal(merged[0].message, '');
  assert.equal(getCleanDisplayMessageText(merged[0]), '');
});

test('merges pending optimistic attachment with incoming server echo during silent poll', () => {
  const pendingOpt = {
    id: 'opt_dm_1767076200000',
    is_own: true,
    pending: true,
    message: '',
    attachments: [{ type: 'image', url: 'https://res.cloudinary.com/demo/image/upload/v1/photo.png' }],
    created_iso: '2026-12-30T14:30:00.000Z',
    display_time: 'Sending...',
  };
  const serverEcho = {
    id: 'aWdf_real_ig_mid_456',
    is_own: true,
    message: '[Media Attachment]',
    attachments: [{ type: 'media', url: 'https://scontent.fmnl1.fbcdn.net/v/t1.15752/photo.png?oh=xyz' }],
    created_iso: '2026-12-30T14:30:01.000Z',
    display_time: 'Dec 30, 2026 • 02:30 PM',
  };

  assert.equal(areChatMessagesDuplicate(serverEcho, pendingOpt), true);
  const merged = deduplicateChatMessages([pendingOpt, serverEcho]);
  assert.equal(merged.length, 1);
  assert.equal(merged[0].pending, false);
  assert.equal(merged[0].id, 'aWdf_real_ig_mid_456');
  assert.equal(merged[0].display_time, 'Dec 30, 2026 • 02:30 PM');
});

test('never collapses two distinct consecutive photo sends with separate platform IDs and CDN URLs', () => {
  const photo1 = {
    id: 'aWdf_photo_001',
    is_own: true,
    message: '[Media Attachment]',
    attachments: [{ type: 'media', url: 'https://lookaside.fbsbx.com/ig_messaging_cdn/asset_1.jpg' }],
    created_iso: '2026-12-30T14:30:05+08:00',
    display_time: 'Dec 30, 2026 • 02:30 PM',
  };
  const photo2 = {
    id: 'aWdf_photo_002',
    is_own: true,
    message: '[Media Attachment]',
    attachments: [{ type: 'media', url: 'https://lookaside.fbsbx.com/ig_messaging_cdn/asset_2.jpg' }],
    created_iso: '2026-12-30T14:30:20+08:00',
    display_time: 'Dec 30, 2026 • 02:30 PM',
  };

  assert.equal(areChatMessagesDuplicate(photo1, photo2), false);
  const merged = deduplicateChatMessages([photo1, photo2]);
  assert.equal(merged.length, 2);
});

test('hides redundant [Media Attachment] label when attachments exist, preserves real captions', () => {
  assert.equal(
    getCleanDisplayMessageText({
      message: '[Media Attachment]',
      attachments: [{ type: 'image', url: 'https://example.com/a.jpg' }],
    }),
    ''
  );
  assert.equal(
    getCleanDisplayMessageText({
      message: 'Check this out!',
      attachments: [{ type: 'image', url: 'https://example.com/a.jpg' }],
    }),
    'Check this out!'
  );
});

test('never merges inbound customer attachment with outbound own attachment', () => {
  const inbound = {
    id: 'aWdf_in_1',
    is_own: false,
    message: '[Media Attachment]',
    attachments: [{ type: 'media', url: 'https://lookaside.fbsbx.com/ig_messaging_cdn/in.jpg' }],
    created_iso: '2026-12-30T14:30:01+08:00',
    display_time: 'Dec 30, 2026 • 02:30 PM',
  };
  const outbound = {
    id: 'msg_out_1',
    is_own: true,
    message: '',
    attachments: [{ type: 'image', url: 'https://res.cloudinary.com/demo/image/upload/v1/out.jpg' }],
    created_iso: '2026-12-30T14:30:02+08:00',
    display_time: 'Dec 30, 2026 • 02:30 PM',
  };

  assert.equal(areChatMessagesDuplicate(inbound, outbound), false);
  assert.equal(deduplicateChatMessages([inbound, outbound]).length, 2);
});
