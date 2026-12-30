(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.GlennBotInboxDedup = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : window, function () {
  function isAttachmentPlaceholderText(text) {
    const clean = String(text || '').trim();
    return clean === '' || clean === '[Media Attachment]' || clean === '[Attachment]';
  }

  function getCleanDisplayMessageText(msg) {
    if (!msg || typeof msg !== 'object') return '';
    const raw = String(msg.message || '').trim();
    const hasAtts = Array.isArray(msg.attachments) && msg.attachments.length > 0;
    if (hasAtts && isAttachmentPlaceholderText(raw)) {
      return '';
    }
    return raw;
  }

  function normalizeAttachmentUrl(url) {
    const raw = String(url || '').trim();
    if (!raw) return '';
    return raw.split('?')[0].replace(/\/+$/, '').toLowerCase();
  }

  function isLocalOrHostedAttachmentUrl(url) {
    const low = String(url || '').trim().toLowerCase();
    if (!low) return false;
    return [
      'res.cloudinary.com',
      '/api/files/',
      'glennardtasico.com',
      'onrender.com',
      'localhost',
      '127.0.0.1',
      'blob:',
    ].some((h) => low.includes(h));
  }

  function isSyntheticLocalMessageId(id) {
    const low = String(id || '').trim().toLowerCase();
    return low.startsWith('msg_') || low.startsWith('opt_dm_') || low.startsWith('local_') || low.startsWith('sent_');
  }

  function messageEpochMs(msg) {
    const iso = String((msg && (msg.created_iso || msg.timestamp)) || '').trim();
    if (!iso) return 0;
    const ms = Date.parse(iso);
    return Number.isNaN(ms) ? 0 : ms;
  }

  function getValidAttachments(msg) {
    if (!msg || !Array.isArray(msg.attachments)) return [];
    return msg.attachments.filter((a) => a && typeof a === 'object' && String(a.url || '').trim());
  }

  function areChatMessagesDuplicate(m1, m2) {
    if (!m1 || !m2 || typeof m1 !== 'object' || typeof m2 !== 'object') return false;
    const id1 = String(m1.id || '').trim();
    const id2 = String(m2.id || '').trim();
    const pid1 = String(m1.platform_message_id || '').trim();
    const pid2 = String(m2.platform_message_id || '').trim();

    if (id1 && id2 && id1 === id2) return true;
    if (pid1 && pid2 && pid1 === pid2) return true;
    if (pid1 && id2 && pid1 === id2) return true;
    if (id1 && pid2 && id1 === pid2) return true;

    if (Boolean(m1.is_own) !== Boolean(m2.is_own)) return false;

    const raw1 = String(m1.message || '').trim();
    const raw2 = String(m2.message || '').trim();
    const dt1 = String(m1.display_time || '').trim();
    const dt2 = String(m2.display_time || '').trim();
    const ep1 = messageEpochMs(m1);
    const ep2 = messageEpochMs(m2);
    const isOnePending = Boolean(m1.pending) !== Boolean(m2.pending);
    const sameDisplayMinute = Boolean(
      dt1 && dt2 && dt1 === dt2 && dt1 !== 'Sending...' && dt1 !== 'Just now'
    );
    const withinTextWindow =
      sameDisplayMinute ||
      isOnePending ||
      (ep1 > 0 && ep2 > 0 && Math.abs(ep1 - ep2) <= 180000);
    const withinAttWindow =
      sameDisplayMinute ||
      isOnePending ||
      (ep1 > 0 && ep2 > 0 && Math.abs(ep1 - ep2) <= 120000);

    if (raw1 && raw1 === raw2 && !isAttachmentPlaceholderText(raw1) && withinTextWindow) {
      return true;
    }

    const atts1 = getValidAttachments(m1);
    const atts2 = getValidAttachments(m2);
    if (atts1.length > 0 && atts2.length > 0 && withinAttWindow) {
      const norm1 = isAttachmentPlaceholderText(raw1) ? '' : raw1;
      const norm2 = isAttachmentPlaceholderText(raw2) ? '' : raw2;
      if (norm1 === norm2) {
        const urls1 = new Set(atts1.map((a) => normalizeAttachmentUrl(a.url)).filter(Boolean));
        const urls2 = new Set(atts2.map((a) => normalizeAttachmentUrl(a.url)).filter(Boolean));
        for (const u of urls1) {
          if (urls2.has(u)) return true;
        }
        const synth1 = isSyntheticLocalMessageId(id1) || Boolean(m1.pending);
        const synth2 = isSyntheticLocalMessageId(id2) || Boolean(m2.pending);
        const hosted1 = atts1.some((a) => isLocalOrHostedAttachmentUrl(a.url));
        const hosted2 = atts2.some((a) => isLocalOrHostedAttachmentUrl(a.url));
        const emptyVsPlaceholder =
          (raw1 === '' && (raw2 === '[Media Attachment]' || raw2 === '[Attachment]')) ||
          (raw2 === '' && (raw1 === '[Media Attachment]' || raw1 === '[Attachment]'));
        if (synth1 !== synth2 || hosted1 !== hosted2 || emptyVsPlaceholder) {
          return true;
        }
      }
    }

    return false;
  }

  function deduplicateChatMessages(messagesArr) {
    if (!Array.isArray(messagesArr) || messagesArr.length === 0) return [];
    const deduped = [];
    for (const rawMsg of messagesArr) {
      if (!rawMsg || typeof rawMsg !== 'object') continue;
      const hasText = Boolean(String(rawMsg.message || '').trim());
      const hasAtts = Array.isArray(rawMsg.attachments) && rawMsg.attachments.length > 0;
      if (!hasText && !hasAtts) continue;

      const existing = deduped.find((ex) => areChatMessagesDuplicate(ex, rawMsg));
      if (existing) {
        const exId = String(existing.id || '').trim();
        const newId = String(rawMsg.id || '').trim();
        if ((isSyntheticLocalMessageId(exId) || existing.pending) && newId && !isSyntheticLocalMessageId(newId) && !rawMsg.pending) {
          existing.id = newId;
        }
        if (existing.pending && !rawMsg.pending) {
          existing.pending = false;
        }
        if ((!existing.display_time || existing.display_time === 'Sending...' || existing.display_time === 'Just now') && rawMsg.display_time && rawMsg.display_time !== 'Sending...') {
          existing.display_time = rawMsg.display_time;
        }
        if (!existing.platform_message_id && rawMsg.platform_message_id) {
          existing.platform_message_id = rawMsg.platform_message_id;
        } else if (isSyntheticLocalMessageId(existing.platform_message_id) && rawMsg.platform_message_id && !isSyntheticLocalMessageId(rawMsg.platform_message_id)) {
          existing.platform_message_id = rawMsg.platform_message_id;
        }
        if ((!existing.attachments || existing.attachments.length === 0) && hasAtts) {
          existing.attachments = rawMsg.attachments;
        }
        const exTxt = String(existing.message || '').trim();
        const newTxt = String(rawMsg.message || '').trim();
        if (isAttachmentPlaceholderText(exTxt) && !isAttachmentPlaceholderText(newTxt)) {
          existing.message = newTxt;
        } else if (isAttachmentPlaceholderText(exTxt) && isAttachmentPlaceholderText(newTxt) && Array.isArray(existing.attachments) && existing.attachments.length > 0) {
          existing.message = '';
        }
      } else {
        deduped.push({ ...rawMsg });
      }
    }
    return deduped;
  }

  return {
    isAttachmentPlaceholderText,
    getCleanDisplayMessageText,
    areChatMessagesDuplicate,
    deduplicateChatMessages,
  };
});
