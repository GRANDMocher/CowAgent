/* New project dialog and multi-agent team chat.
   Split out of console.js. These are classic scripts sharing one global
   scope; see channel/web/README.md before changing the load order. */

// =====================================================================
// 新项目弹窗（会话面板 / 输入框的“新项目”入口）
// =====================================================================
let _npState = { agentId: '', projectDir: '', projectName: '', recents: [], projectsRoot: '' };

function _npProjectName(path) {
    return String(path || '').split(/[\\/]/).filter(Boolean).pop() || String(path || '');
}

function openNewProjectModal(event) {
    if (event) { event.preventDefault(); event.stopPropagation(); }
    const modal = document.getElementById('new-project-modal');
    if (!modal) { newChat(true); return; }
    const agents = enabledAgents();
    if (!agents.length) { newChat(true); return; }
    const preferred = agents.some(a => a.id === activeAgentId)
        ? activeAgentId
        : (agents.some(a => a.id === defaultAgentId) ? defaultAgentId : agents[0].id);
    const current = _wsSelState.current;
    _npState = {
        agentId: preferred,
        projectDir: current ? current.path : '',
        projectName: current ? current.name : '',
        recents: Array.isArray(_wsSelState.recents) ? _wsSelState.recents.slice() : [],
        projectsRoot: _wsSelState.projectsRoot || '',
    };
    const status = document.getElementById('new-project-status');
    if (status) status.textContent = '';
    renderNewProjectModal();
    modal.classList.remove('hidden');
    // 拉取最新的最近项目列表与项目根目录（不阻塞弹窗打开）。
    let url = `/api/projects?session=${encodeURIComponent(sessionId)}`;
    if (activeAgentId) url += `&agent=${encodeURIComponent(activeAgentId)}`;
    fetch(url).then(r => r.json()).then(data => {
        if (data.status !== 'success') return;
        _npState.recents = data.recents || [];
        _npState.projectsRoot = data.projects_root || '';
        if (!_npState.projectDir && data.current) {
            _npState.projectDir = data.current.path;
            _npState.projectName = data.current.name;
        }
        if (!document.getElementById('new-project-modal')?.classList.contains('hidden')) renderNewProjectModal();
    }).catch(() => {});
}

function closeNewProjectModal() {
    document.getElementById('new-project-modal')?.classList.add('hidden');
}

function renderNewProjectModal() {
    const box = document.getElementById('new-project-folder-box');
    const nameEl = document.getElementById('new-project-folder-name');
    const pathEl = document.getElementById('new-project-folder-path');
    if (box && nameEl && pathEl) {
        const has = !!_npState.projectDir;
        box.classList.toggle('empty', !has);
        nameEl.textContent = has
            ? (_npState.projectName || _npProjectName(_npState.projectDir))
            : t('new_project_no_folder');
        pathEl.textContent = has ? _npState.projectDir : '';
    }
    const recentsWrap = document.getElementById('new-project-recents-wrap');
    const recentsEl = document.getElementById('new-project-recents');
    if (recentsWrap && recentsEl) {
        const recents = _npState.recents || [];
        recentsWrap.classList.toggle('hidden', !recents.length);
        recentsEl.innerHTML = recents.map(r => {
            const active = _npState.projectDir && r.path === _npState.projectDir;
            return `<button type="button" class="np-recent-row${active ? ' on' : ''}"
                        title="${escapeHtml(r.path)}" onclick="npSelectRecent('${_wsAttr(r.path)}')">
                <i class="fas fa-folder"></i>
                <span class="np-recent-name">${escapeHtml(r.name || _npProjectName(r.path))}</span>
                ${active ? '<i class="fas fa-check np-check"></i>' : ''}
            </button>`;
        }).join('');
    }
    const agentsEl = document.getElementById('new-project-agents');
    if (agentsEl) {
        agentsEl.innerHTML = enabledAgents().map(agent => {
            const on = agent.id === _npState.agentId;
            return `<button type="button" class="team-chat-row${on ? ' on' : ''}" onclick="npSelectAgent('${escapeHtml(agent.id)}')">
                ${agentAvatarHTML(agent, 28)}
                <span class="team-chat-name">${escapeHtml(agent.name)}</span>
                <span class="team-chat-check"><i class="fas ${on ? 'fa-circle-check' : 'fa-circle'}"></i></span>
            </button>`;
        }).join('');
    }
}

function npSelectAgent(agentId) {
    _npState.agentId = agentId;
    const status = document.getElementById('new-project-status');
    if (status) status.textContent = '';
    renderNewProjectModal();
}

function npSelectRecent(path) {
    _npState.projectDir = path;
    _npState.projectName = _npProjectName(path);
    const status = document.getElementById('new-project-status');
    if (status) status.textContent = '';
    renderNewProjectModal();
}

function npPickFolder() {
    openServerFolderPicker(path => {
        _npState.projectDir = path;
        _npState.projectName = _npProjectName(path);
        renderNewProjectModal();
    }, {
        title: t('new_project_folder'),
        okText: t('new_project_pick_confirm'),
    });
}

function npCreateFolder() {
    openKnowledgeDialog({
        title: t('new_project_new_folder'),
        subtitle: (t('ws_sel_new_subtitle') || '').replace('{root}', _npState.projectsRoot || ''),
        label: t('ws_sel_new_placeholder'),
        hint: t('ws_sel_new_hint'),
        icon: 'fa-folder-plus',
        value: '',
        validate: (v) => {
            v = (v || '').trim();
            if (!v) return t('ws_sel_name_required');
            if (v.includes('/') || v.includes('\\')) return t('ws_sel_name_no_slash');
            return '';
        },
        onSubmit: async (name) => {
            try {
                const res = await fetch('/api/projects/create', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ name: name.trim() }),
                });
                const data = await res.json();
                if (data.status !== 'success') throw new Error(data.message || 'failed');
                _npState.projectDir = data.path || '';
                _npState.projectName = _npProjectName(_npState.projectDir);
                if (Array.isArray(data.recents)) _npState.recents = data.recents;
                if (data.projects_root) _npState.projectsRoot = data.projects_root;
                renderNewProjectModal();
                return true;
            } catch (e) {
                const errorEl = document.getElementById('knowledge-dialog-error');
                if (errorEl) {
                    errorEl.textContent = String(e.message || e);
                    errorEl.classList.remove('hidden');
                }
                return null;
            }
        },
    });
}

// 把新会话绑定到选定的项目目录；后端响应返回后同步左侧项目列表。
async function _bindProjectToSession(sid, agentId, projectDir) {
    if (!sid || !projectDir) return false;
    const data = await _wsSelApply('/api/projects/select', {
        session: sid, agent: agentId, project_dir: projectDir,
    });
    if (!data) return false;
    const entry = _sessionItems.find(s => s.session_id === sid);
    if (entry) {
        entry.project = data.current
            ? { path: data.current.path, name: data.current.name }
            : { path: projectDir, name: _npProjectName(projectDir) };
        _renderSessionList();
    }
    return true;
}

async function submitNewProject() {
    const status = document.getElementById('new-project-status');
    if (status) status.textContent = '';
    if (!_npState.projectDir) {
        if (status) status.textContent = t('new_project_folder_required');
        return;
    }
    if (!_npState.agentId || !enabledAgents().some(a => a.id === _npState.agentId)) {
        if (status) status.textContent = t('new_project_agent_required');
        return;
    }
    const projectDir = _npState.projectDir;
    const agentId = _npState.agentId;
    closeNewProjectModal();
    if (agentId !== activeAgentId) {
        activeAgentId = agentId;
        localStorage.setItem('cow_active_agent', activeAgentId);
        renderComposerIdentity();
    }
    newChat(true);
    const sid = sessionId;
    const aid = activeAgentId;
    await _bindProjectToSession(sid, aid, projectDir);
}

function openAgentCreateFromNewProject() {
    closeNewProjectModal();
    openAgentCreateFromModal();
}

// =====================================================================
// 多智能体对话
// =====================================================================

// The first checked Agent owns the conversation; the rest are invited as guests.
let _teamChatPicks = [];
let _teamChatProjectDir = '';

function openTeamChatFromNewProject() {
    const owner = _npState.agentId;
    _teamChatProjectDir = _npState.projectDir || '';
    closeNewProjectModal();
    openTeamChatModal(owner);
}

function openTeamChatModal(ownerId) {
    const preferred = ownerId || activeAgentId || defaultAgentId;
    _teamChatPicks = enabledAgents().some(a => a.id === preferred) ? [preferred] : [defaultAgentId];
    const status = document.getElementById('team-chat-status');
    if (status) status.textContent = '';
    renderTeamChatList();
    document.getElementById('team-chat-modal')?.classList.remove('hidden');
}

function closeTeamChatModal() {
    document.getElementById('team-chat-modal')?.classList.add('hidden');
    _teamChatProjectDir = '';
}

/** From the group-chat picker, jump to creating a new Agent. */
function openAgentCreateFromModal() {
    closeTeamChatModal();
    navigateTo('agents');
    if (typeof openAgentCreateForm === 'function') openAgentCreateForm();
}

function toggleTeamChatPick(agentId) {
    const i = _teamChatPicks.indexOf(agentId);
    if (i === -1) _teamChatPicks.push(agentId);
    else _teamChatPicks.splice(i, 1);
    renderTeamChatList();
}

function renderTeamChatList() {
    const list = document.getElementById('team-chat-list');
    if (!list) return;
    list.innerHTML = enabledAgents().map(agent => {
        const rank = _teamChatPicks.indexOf(agent.id);
        const on = rank !== -1;
        const owner = rank === 0;
        return `<button type="button" class="team-chat-row${on ? ' on' : ''}" onclick="toggleTeamChatPick('${escapeHtml(agent.id)}')">
            ${agentAvatarHTML(agent, 28)}
            <span class="team-chat-name">${escapeHtml(agent.name)}</span>
            ${owner ? `<span class="team-chat-owner">${escapeHtml(t('new_team_chat_owner'))}</span>` : ''}
            <span class="team-chat-check"><i class="fas ${on ? 'fa-circle-check' : 'fa-circle'}"></i></span>
        </button>`;
    }).join('');
}

function startTeamChat() {
    const picks = _teamChatPicks.filter(id => enabledAgents().some(a => a.id === id));
    if (picks.length < 2) {
        const status = document.getElementById('team-chat-status');
        if (status) status.textContent = t('new_team_chat_min');
        return;
    }
    const projectDir = _teamChatProjectDir;
    closeTeamChatModal();
    const [owner, ...guests] = picks;
    activeAgentId = owner;
    localStorage.setItem('cow_active_agent', activeAgentId);
    newChat(true);
    if (typeof resetWorkspaceToAgentRoot === 'function') resetWorkspaceToAgentRoot();
    const sid = sessionId;
    const aid = activeAgentId;
    if (projectDir) _bindProjectToSession(sid, aid, projectDir).catch(() => {});
    // The fresh session exists client-side; invite the guests onto it so the
    // very first message already goes to a group.
    setTeamMembers(guests).then(() => renderComposerIdentity());
}

function newChat(optimistic = true, inherit = true) {
    // A fresh session resets the preview panel, discarding an open editor.
    if (typeof wsGuardUnsaved === 'function'
        && !wsGuardUnsaved(() => newChat(optimistic, inherit))) return;

    // Do NOT close active streams: other sessions keep streaming in the
    // background (each stream self-guards against the foreign view) and their
    // replies still complete and persist.

    // Generate a fresh session and persist it so the next page load also starts clean
    sessionId = generateSessionId();
    localStorage.setItem(activeSessionStorageKey(), sessionId);
    if (typeof clearComposerQuote === 'function') clearComposerQuote();
    swapComposerDraft();
    refreshWorkspaceSelector();  // a fresh session starts on the default workspace
    refreshSessionSettings();    // ... and on the global model / permission
    if (typeof wsOnSessionSwitch === 'function') wsOnSessionSwitch();
    resetSendBtnSendMode();  // fresh session has no in-flight reply
    startPolling();  // bump generation so old loop self-cancels, new loop uses fresh sessionId
    if (typeof resetTimeline === 'function') resetTimeline();
    messagesDiv.innerHTML = '';
    resetChatScrollForSession();
    const ws = document.createElement('div');
    ws.id = 'welcome-screen';
    ws.className = 'flex flex-col items-center justify-center h-full px-6 pb-16';
    ws.style.paddingTop = '6vh';
    ws.innerHTML = `
        <img src="/assets/logo.jpg" alt="CowAgent" class="w-16 h-16 rounded-2xl mb-6 shadow-lg shadow-primary-500/20">
        <h1 class="text-2xl font-bold text-slate-800 dark:text-slate-100 mb-3">${appConfig.title || 'CowAgent'}</h1>
        <p class="text-slate-500 dark:text-slate-400 text-center max-w-lg mb-10 leading-relaxed" data-i18n="welcome_subtitle">${t('welcome_subtitle')}</p>
        <div class="grid grid-cols-2 sm:grid-cols-3 gap-3 w-full max-w-2xl">
            <div class="example-card group bg-panel border border-slate-200 dark:border-white/10 rounded-xl p-4 cursor-pointer hover:border-primary-300 dark:hover:border-primary-600 hover:shadow-md transition-all duration-200">
                <div class="flex items-center gap-2 mb-2">
                    <div class="w-7 h-7 rounded-lg bg-blue-50 dark:bg-blue-900/30 flex items-center justify-center">
                        <i class="fas fa-folder-open text-blue-500 text-xs"></i>
                    </div>
                    <span class="font-medium text-sm text-slate-700 dark:text-slate-200" data-i18n="example_sys_title">${t('example_sys_title')}</span>
                </div>
                <p class="text-sm text-slate-500 dark:text-slate-400 leading-relaxed" data-i18n="example_sys_text">${t('example_sys_text')}</p>
            </div>
            <div class="example-card group bg-panel border border-slate-200 dark:border-white/10 rounded-xl p-4 cursor-pointer hover:border-primary-300 dark:hover:border-primary-600 hover:shadow-md transition-all duration-200">
                <div class="flex items-center gap-2 mb-2">
                    <div class="w-7 h-7 rounded-lg bg-amber-50 dark:bg-amber-900/30 flex items-center justify-center">
                        <i class="fas fa-clock text-amber-500 text-xs"></i>
                    </div>
                    <span class="font-medium text-sm text-slate-700 dark:text-slate-200" data-i18n="example_task_title">${t('example_task_title')}</span>
                </div>
                <p class="text-sm text-slate-500 dark:text-slate-400 leading-relaxed" data-i18n="example_task_text">${t('example_task_text')}</p>
            </div>
            <div class="example-card group bg-panel border border-slate-200 dark:border-white/10 rounded-xl p-4 cursor-pointer hover:border-primary-300 dark:hover:border-primary-600 hover:shadow-md transition-all duration-200">
                <div class="flex items-center gap-2 mb-2">
                    <div class="w-7 h-7 rounded-lg bg-emerald-50 dark:bg-emerald-900/30 flex items-center justify-center">
                        <i class="fas fa-code text-emerald-500 text-xs"></i>
                    </div>
                    <span class="font-medium text-sm text-slate-700 dark:text-slate-200" data-i18n="example_code_title">${t('example_code_title')}</span>
                </div>
                <p class="text-sm text-slate-500 dark:text-slate-400 leading-relaxed" data-i18n="example_code_text">${t('example_code_text')}</p>
            </div>
            <div class="example-card group bg-panel border border-slate-200 dark:border-white/10 rounded-xl p-4 cursor-pointer hover:border-primary-300 dark:hover:border-primary-600 hover:shadow-md transition-all duration-200">
                <div class="flex items-center gap-2 mb-2">
                    <div class="w-7 h-7 rounded-lg bg-violet-50 dark:bg-violet-900/30 flex items-center justify-center">
                        <i class="fas fa-book text-violet-500 text-xs"></i>
                    </div>
                    <span class="font-medium text-sm text-slate-700 dark:text-slate-200" data-i18n="example_knowledge_title">${t('example_knowledge_title')}</span>
                </div>
                <p class="text-sm text-slate-500 dark:text-slate-400 leading-relaxed" data-i18n="example_knowledge_text">${t('example_knowledge_text')}</p>
            </div>
            <div class="example-card group bg-panel border border-slate-200 dark:border-white/10 rounded-xl p-4 cursor-pointer hover:border-primary-300 dark:hover:border-primary-600 hover:shadow-md transition-all duration-200">
                <div class="flex items-center gap-2 mb-2">
                    <div class="w-7 h-7 rounded-lg bg-rose-50 dark:bg-rose-900/30 flex items-center justify-center">
                        <i class="fas fa-puzzle-piece text-rose-500 text-xs"></i>
                    </div>
                    <span class="font-medium text-sm text-slate-700 dark:text-slate-200" data-i18n="example_skill_title">${t('example_skill_title')}</span>
                </div>
                <p class="text-sm text-slate-500 dark:text-slate-400 leading-relaxed" data-i18n="example_skill_text">${t('example_skill_text')}</p>
            </div>
            <div class="example-card group bg-panel border border-slate-200 dark:border-white/10 rounded-xl p-4 cursor-pointer hover:border-primary-300 dark:hover:border-primary-600 hover:shadow-md transition-all duration-200" data-send="/help">
                <div class="flex items-center gap-2 mb-2">
                    <div class="w-7 h-7 rounded-lg bg-slate-100 dark:bg-slate-800 flex items-center justify-center">
                        <i class="fas fa-terminal text-slate-500 text-xs"></i>
                    </div>
                    <span class="font-medium text-sm text-slate-700 dark:text-slate-200" data-i18n="example_web_title">${t('example_web_title')}</span>
                </div>
                <p class="text-sm text-slate-500 dark:text-slate-400 leading-relaxed" data-i18n="example_web_text">${t('example_web_text')}</p>
            </div>
        </div>
    `;
    messagesDiv.appendChild(ws);
    renderComposerIdentity();
    refreshModelSetup();
    ws.querySelectorAll('.example-card').forEach(card => {
        card.addEventListener('click', () => {
            const sendText = card.dataset.send;
            if (sendText) {
                chatInput.value = sendText;
                chatInput.dispatchEvent(new Event('input'));
                chatInput.focus();
                return;
            }
            const textEl = card.querySelector('[data-i18n*="text"]');
            if (textEl) {
                chatInput.value = textEl.textContent;
                chatInput.dispatchEvent(new Event('input'));
                chatInput.focus();
            }
        });
    });
    if (currentView !== 'chat') navigateTo('chat');

    // Show panel and load full session list, then prepend the new session on top
    const panel = document.getElementById('session-panel');
    if (panel && !sessionPanelOpen) {
        sessionPanelOpen = true;
        panel.classList.remove('hidden');
        _showSessionOverlay();
        _persistPanelState();
    }
    // Only prepend an optimistic "new chat" item when this is a real new-chat
    // action. When called after deleting the current session, skip it: the
    // fresh session has no backend record yet, so inserting it would leave an
    // empty, undeletable item in the list (deleting it just spawns another).
    const newSid = sessionId;
    if (optimistic) {
        loadSessionList(() => _addOptimisticSessionItem(newSid));
    } else {
        loadSessionList();
    }
}

