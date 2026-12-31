/* Memory file and skill definition viewers/editors.
   Split out of console.js. These are classic scripts sharing one global
   scope; see channel/web/README.md before changing the load order. */

// =====================================================================
// Document viewers (memory files, skill definitions)
// =====================================================================

/**
 * Read one file's text for an editor. Throws on an API error so the editor can
 * report it.
 *
 * No session is passed on purpose. Memory files are anchored to the agent's
 * state root, and a session with a project open would resolve the same relative
 * path against that project instead.
 *
 * `agentId` IS passed explicitly: the memory page has its own Agent picker
 * (`viewingMemoryAgentId`) and can be showing a different Agent than the one
 * the chat is active on, which the global fetch wrapper would otherwise inject
 * and send the read/write to the wrong workspace.
 */
async function docReadFile(relPath, agentId) {
    const res = await fetch(`/api/workspace/read?path=${encodeURIComponent(relPath)}&agent_id=${encodeURIComponent(agentId || '')}`);
    const data = await res.json();
    if (data.status !== 'success') throw new Error(data.message || 'read failed');
    return data;
}

/** Save one file's text. Returns the raw response, a conflict included. */
async function docWriteFile(relPath, agentId, content, expectedMtime) {
    const res = await fetch('/api/workspace/write', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            path: relPath,
            content: content,
            agent_id: agentId || '',
            expected_mtime: expectedMtime,
        }),
    });
    return res.json();
}

/** Render Markdown into a viewer body. */
function docRenderBody(id, content) {
    const el = document.getElementById(id);
    if (!el) return;
    el.innerHTML = renderMarkdown(content || '');
    applyHighlighting(el);
}

/** Put a document's name in a viewer title, with a dot while it is unsaved. */
function docRenderTitle(id, name, state) {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = name || '';
    if (state && state.dirty) {
        el.insertAdjacentHTML('beforeend', ' <span class="doc-dirty-dot">•</span>');
    }
}

/**
 * Ask about any unsaved document edit before something tears its page down.
 *
 * @param {function} next - retried once the user agrees to lose the edits.
 * @returns {boolean} true when nothing is at stake and the caller may proceed.
 */
function docGuardUnsaved(next) {
    return memoryEditor.guard(next) && skillEditor.guard(next) && knowledgeEditor.guard(next);
}

const memoryEditor = createDocEditor({
    body: () => document.getElementById('memory-viewer-content'),
    buttons: () => ({}),
    canEdit: () => false,
    render: (doc) => docRenderBody('memory-viewer-content', doc.content),
    onState: (state) => {
        docRenderTitle('memory-viewer-title', memoryEditor.current()?.filename, state);
        _syncMemoryDeleteButton();
    },
});

/** Show the delete action only for a daily memory file that is not being edited. */
function _syncMemoryDeleteButton() {
    const button = document.getElementById('memory-btn-delete');
    if (!button) return;
    const doc = memoryEditor.current();
    button.classList.toggle('hidden',
        !doc || !doc.deletable || memoryEditor.isEditing());
}

async function openMemoryFile(item) {
    if (!item?.file_id) return;
    const agent = viewingMemoryAgentId();
    const seq = ++memoryRequest;
    const params = new URLSearchParams({ agent_id: agent, file_id: item.file_id,
        project_id: item.project_id, include_archived: item.status === 'archived' ? '1' : '0' });
    try {
        const data = await (await fetch('/api/memory/content?' + params)).json();
        if (seq !== memoryRequest || agent !== viewingMemoryAgentId()) return;
        if (data.status !== 'success') throw Error();
        document.getElementById('memory-panel-list').classList.add('hidden');
        document.getElementById('memory-panel-viewer').classList.remove('hidden');
        memoryEditor.open({
            filename: memoryProjectLabel(item) + ' · ' + (item.memory_date || t('memory_points')),
            agentId: agent, projectId: item.project_id, fileId: item.file_id,
            deletable: item.memory_type === 'detail' && data.project_status === 'active',
            content: data.content || '',
        });
    } catch (_) { _wsToast(t('memory_error')); }
}

/** Delete the open daily memory file after confirmation. */
function deleteMemoryDocument() {
    const doc = memoryEditor.current();
    if (!doc || !doc.deletable) return;
    // Unsaved edits first, then the irreversible delete itself.
    if (!memoryEditor.guard(() => deleteMemoryDocument())) return;
    showConfirmDialog({
        title: t('memory_delete_title'),
        message: t('memory_delete_confirm').replace('{name}', doc.filename),
        okText: t('confirm_yes'),
        cancelText: t('confirm_cancel'),
        onConfirm: async () => {
            try {
                const res = await fetch(`/api/memory/delete?agent_id=${encodeURIComponent(doc.agentId || '')}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ file_id: doc.fileId, project_id: doc.projectId }),
                });
                const data = await res.json();
                if (data.status !== 'success') throw new Error(data.message || 'delete failed');
                memoryEditor.forget();
                document.getElementById('memory-panel-viewer').classList.add('hidden');
                document.getElementById('memory-panel-list').classList.remove('hidden');
                loadMemoryView(memoryPage);
            } catch (e) {
                _wsToast(`${t('memory_delete_failed')}: ${e.message}`);
            }
        },
    });
}

function closeMemoryViewer() {
    if (!memoryEditor.guard(closeMemoryViewer)) return;
    memoryEditor.forget();
    document.getElementById('memory-panel-viewer').classList.add('hidden');
    document.getElementById('memory-panel-list').classList.remove('hidden');
    // A save changed the size and timestamp the list shows.
    loadMemoryView(memoryPage);
}

// Reloading or closing the tab drops an unsaved edit. All the browser allows
// here is its own generic prompt, which still beats losing the text in silence.
window.addEventListener('beforeunload', (e) => {
    if (!memoryEditor.isDirty() && !skillEditor.isDirty() && !knowledgeEditor.isDirty()) return;
    e.preventDefault();
    e.returnValue = '';
});

