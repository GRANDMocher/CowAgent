/* Memory file list.
   Split out of console.js. These are classic scripts sharing one global
   scope; see channel/web/README.md before changing the load order. */

// =====================================================================
// Memory View
// =====================================================================
let memoryPage = 1;
const memoryPageSize = 10;

function switchMemoryTab(tab) {
    // 记忆页只剩「记忆文件」一个分页且已去掉标签按钮，旧链接/路由传参统一忽略。
    tab = 'files';
    loadMemoryView(1);
    routeNoteTab('memory', tab);
}

function _memoryEmptyState(title) {
    const emptyEl = document.getElementById('memory-empty');
    const listEl = document.getElementById('memory-list');
    if (!emptyEl || !listEl) return;
    const emptyIcon = emptyEl.querySelector('i');
    const emptyTitle = emptyEl.querySelector('p');
    emptyIcon.className = 'fas fa-brain text-purple-400 text-xl';
    emptyTitle.textContent = title;
    emptyEl.classList.remove('hidden');
    listEl.classList.add('hidden');
}

/** 切换模拟用户后刷新记忆页：只保留该用户自己的智能体。 */
function refreshMemoryViewForCurrentUser() {
    ++memoryRequest;
    document.getElementById('memory-project')?.replaceChildren();
    document.getElementById('memory-author')?.replaceChildren();
    document.getElementById('memory-viewer-content')?.replaceChildren();
    document.getElementById('memory-table-body')?.replaceChildren();
    if (typeof memoryEditor !== 'undefined') memoryEditor.forget();
    if (typeof currentView === 'undefined' || currentView !== 'memory') return;
    document.getElementById('memory-panel-viewer')?.classList.add('hidden');
    document.getElementById('memory-panel-list')?.classList.remove('hidden');
    loadMemoryView(1);
}

// Ignore late fetches after changing projects or users.
let memoryRequest = 0;
function memoryProjectLabel(item) {
    const name = item.kind === 'default' ? t('memory_default') : item.project_name;
    const suffix = item.status === 'archived' ? t('memory_archive') :
        item.status === 'unavailable' ? t('memory_unavailable') : '';
    return name + (suffix ? ' · ' + suffix : '') + (item.kind === 'default' ? '' : ' · ' + item.project_id.slice(0, 6));
}

function memoryAuthorLabel(agent) {
    if (!agent) return '—';
    const state = agent.status === 'active' ? '' : ' · ' + t(agent.status === 'disabled' ? 'memory_disabled' : 'memory_deleted');
    return agent.name + state + ' · ' + agent.agent_uid.slice(0, 6);
}

function resetMemoryFilter(keepType) {
    document.getElementById('memory-author').value = '';
    if (!keepType) document.getElementById('memory-type').value = 'long_term';
    loadMemoryView(1);
}

async function loadMemoryView(page = 1) {
    const seq = ++memoryRequest;
    // 刷新直达记忆页时，先等用户与智能体清单就绪，再判断是否有可用智能体。
    if (!agentCatalog.length) {
        _memoryEmptyState(t('memory_loading'));
        const roster = await (initialAgentCatalog || loadAgentCatalog());
        if (seq !== memoryRequest || currentView !== 'memory') return;
        if (!roster && !agentCatalog.length) return _memoryEmptyState(t('memory_error'));
    }
    const agent = viewingMemoryAgentId();
    const project = document.getElementById('memory-project');
    const author = document.getElementById('memory-author');
    const type = document.getElementById('memory-type').value;
    const pagination = document.getElementById('memory-pagination');
    const body = document.getElementById('memory-table-body');
    pagination.replaceChildren();
    body.replaceChildren();
    memoryPage = page;
    author.hidden = type !== 'detail';
    if (!agent) return _memoryEmptyState(t('memory_no_own_agent'));
    const params = new URLSearchParams({ page, page_size: memoryPageSize, agent_id: agent,
        project_id: project.value, memory_type: type, agent_uid: author.hidden ? '' : author.value,
        include_archived: document.getElementById('memory-archived').checked ? '1' : '0' });
    try {
        const data = await (await fetch('/api/memory?' + params)).json();
        if (seq !== memoryRequest || agent !== viewingMemoryAgentId()) return;
        if (data.status !== 'success') {
            project.replaceChildren();
            author.replaceChildren();
            return _memoryEmptyState(t(data.code === 'migration_required' ? 'memory_migration' : 'memory_error'));
        }
        project.replaceChildren(...data.projects.map(p => new Option(memoryProjectLabel(p), p.project_id)));
        project.value = data.project_id;
        const selected = data.projects.find(p => p.project_id === data.project_id);
        // New projects often have daily records before the first Deep Dream.
        const types = document.getElementById('memory-type');
        for (const option of types.options) {
            const count = selected?.counts[option.value] || 0;
            option.disabled = !count;
            option.textContent = t(option.dataset.i18n) + ' (' + count + ')';
        }
        if (selected && !selected.counts[type]) {
            types.value = type === 'long_term' ? 'detail' : 'long_term';
            return resetMemoryFilter(true);
        }
        const uid = author.value;
        author.replaceChildren(new Option(t('memory_authors'), ''), ...(selected?.participants || [])
            .map(a => new Option(memoryAuthorLabel(a), a.agent_uid)));
        if (uid && selected?.participants.some(a => a.agent_uid === uid)) author.value = uid;
        else if (uid) return loadMemoryView(1);
        if (!data.files.length && page > 1) return loadMemoryView(page - 1);
        if (!data.files.length) return _memoryEmptyState(t('memory_empty'));
        document.getElementById('memory-empty').classList.add('hidden');
        document.getElementById('memory-list').classList.remove('hidden');
        for (const file of data.files) {
            const row = body.insertRow();
            row.className = 'border-b border-slate-100 dark:border-white/10 hover:bg-slate-50 dark:hover:bg-white/5 cursor-pointer';
            row.onclick = () => openMemoryFile(file);
            const button = document.createElement('button');
            button.textContent = file.memory_date || t('memory_points');
            button.className = 'text-accent font-medium px-4 py-3 text-sm';
            row.insertCell().append(button);
            for (const value of [t(file.memory_date ? 'memory_details' : 'memory_points'),
                memoryAuthorLabel(file.agent), new Date(file.updated_at * 1000).toLocaleString()]) {
                const cell = row.insertCell();
                cell.className = 'px-4 py-3 text-sm';
                cell.textContent = value;
            }
        }
        const pages = Math.ceil(data.total / memoryPageSize);
        if (pages > 1) {
            for (const step of [-1, 1]) {
                const btn = document.createElement('button');
                btn.textContent = step < 0 ? '←' : '→';
                btn.disabled = page + step < 1 || page + step > pages;
                btn.onclick = () => loadMemoryView(page + step);
                pagination.append(btn);
                if (step < 0) pagination.append(page + ' / ' + pages);
            }
        }
    } catch (_) {
        if (seq === memoryRequest) _memoryEmptyState(t('memory_error'));
    }
}
