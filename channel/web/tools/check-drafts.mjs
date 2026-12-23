// Run the actual draft initialization against saved data from previous versions.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../static/js/chat/session-status.js', import.meta.url), 'utf8');

function restore(drafts, unread) {
    const storage = { cow_chat_drafts: drafts, cow_unread_sessions: unread };
    const noop = () => {};
    const page = {
        localStorage: { getItem: key => JSON.stringify(storage[key]) },
        sessionId: 'current',
        runtimeSessionKey: id => id,
        chatInput: { value: '', addEventListener: noop },
        document: { addEventListener: noop },
        window: { addEventListener: noop },
        renderAttachmentPreview: noop,
        autoResizeComposer: noop,
        updateSendBtnState: noop,
        pendingAttachments: [],
        sessionActiveRequest: {},
        activeAgentId: 'agent',
    };
    runInNewContext(source, page);
    return page;
}

const legacy = restore({ current: { text: 'draft' } }, {});
assert.equal(legacy.chatInput.value, 'draft');
assert.equal(legacy.pendingAttachments.length, 0);
assert.equal(legacy.sessionStatusOf('other'), '');
const current = restore({ current: { text: 'note', attachments: [null, { name: 'a' }] } }, ['other']);
assert.equal(current.pendingAttachments.length, 1);
assert.equal(current.sessionStatusOf('other'), 'unread');
assert.equal(restore({ current: 1 }, []).chatInput.value, '');
console.log('Draft and unread state checks passed.');
