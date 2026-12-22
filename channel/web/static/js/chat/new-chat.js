/* New project dialog and multi-agent team chat.
   Split out of console.js. These are classic scripts sharing one global
   scope; see channel/web/README.md before changing the load order. */

// =====================================================================
// 新项目弹窗（会话面板 / 输入框的“新项目”入口）
// =====================================================================
let _npState = { projectDir: '', projectName: '', recents: [], projectsRoot: '' };

function _npProjectName(path) {
    return String(path || '').split(/[\\/]/).filter(Boolean).pop() || String(path || '');
}

function openNewProjectModal(event) {
    if (event) { event.preventDefault(); event.stopPropagation(); }
    const modal = document.getElementById('new-project-modal');
    if (!modal) { newChat(true); return; }
    const current = _wsSelState.current;
    _npState = {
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
    // 新建对话绑定项目后展开该项目的下拉栏，让刚创建的对话直接可见。
    const expandPath = data.current ? data.current.path : projectDir;
    if (typeof expandProjectGroup === 'function') expandProjectGroup(expandPath);
    // 会话列表刷新是异步的，若刚创建的会话还没来得及进入列表则补一条占位，
    // 避免项目下拉栏里暂时显示“暂无对话”。
    if (typeof _addOptimisticSessionItem === 'function'
        && !_sessionItems.some(s => s.session_id === sid)) {
        _addOptimisticSessionItem(sid);
    } else if (entry) {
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
    try {
        const res = await fetch('/api/projects/register', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path: _npState.projectDir }),
        });
        const data = await res.json();
        if (data.status !== 'success') {
            if (status) status.textContent = data.message || 'failed';
            return;
        }
    } catch (e) {
        if (status) status.textContent = String(e.message || e);
        return;
    }
    closeNewProjectModal();
    // 只登记项目，不自动创建对话；对话由项目下拉栏右侧的“新建对话”创建。
    loadSessionList();
    if (typeof refreshWorkspaceSelector === 'function') refreshWorkspaceSelector();
}

// =====================================================================
// 项目列表「新建对话」：先选择智能体，再创建对话
// =====================================================================
let _newChatPickState = { projectPath: '', isProject: false, agentId: '' };

// 项目列表「新建对话」只允许选择当前模拟用户自己的启用智能体。
function newChatOwnAgents() {
    const agents = typeof enabledAgents === 'function' ? enabledAgents() : [];
    if (typeof agentBelongsToCurrentUser !== 'function') return agents;
    return agents.filter(agentBelongsToCurrentUser);
}

// 打开智能体选择弹窗；没有自己的智能体时展示空状态并禁用开始。
function openNewChatAgentModal(projectPath, isProject) {
    const agents = newChatOwnAgents();
    // 默认选中当前智能体，其次当前用户的默认智能体，最后清单第一个。
    const ownDefault = agents.find(a => typeof agentIsDefaultForOwner === 'function' && agentIsDefaultForOwner(a));
    const preferred = [activeAgentId, ownDefault && ownDefault.id, defaultAgentId]
        .find(id => id && agents.some(a => a.id === id)) || (agents[0] && agents[0].id) || '';
    _newChatPickState = {
        projectPath: projectPath || '',
        isProject: !!isProject,
        agentId: preferred,
    };
    const projectEl = document.getElementById('new-chat-agent-project');
    if (projectEl) {
        projectEl.textContent = isProject
            ? `「${_npProjectName(projectPath)}」`
            : `「${t('ws_default_workspace')}」`;
    }
    renderNewChatAgentList();
    const startBtn = document.getElementById('new-chat-agent-start');
    if (startBtn) startBtn.disabled = !agents.length;
    document.getElementById('new-chat-agent-modal')?.classList.remove('hidden');
}

function closeNewChatAgentModal() {
    document.getElementById('new-chat-agent-modal')?.classList.add('hidden');
}

function pickNewChatAgent(agentId) {
    _newChatPickState.agentId = agentId;
    renderNewChatAgentList();
}

function renderNewChatAgentList() {
    const list = document.getElementById('new-chat-agent-list');
    if (!list) return;
    const agents = newChatOwnAgents();
    if (!agents.length) {
        list.innerHTML = `<div class="session-empty">${escapeHtml(t('new_chat_no_own_agent'))}</div>`;
        return;
    }
    list.innerHTML = agents.map(agent => {
        const on = agent.id === _newChatPickState.agentId;
        return `<button type="button" class="team-chat-row${on ? ' on' : ''}"
                        onclick="pickNewChatAgent('${escapeHtml(agent.id)}')">
            ${agentAvatarHTML(agent, 28)}
            <span class="team-chat-name">${escapeHtml(agent.name)}</span>
            <span class="team-chat-check"><i class="fas ${on ? 'fa-circle-check' : 'fa-circle'}"></i></span>
        </button>`;
    }).join('');
}

// 确认选择后按所选智能体创建对话，并沿用原有的项目绑定流程。
function confirmNewChatInProject() {
    const { projectPath, isProject, agentId } = _newChatPickState;
    if (!agentId) return;
    closeNewChatAgentModal();
    newChatInProject(projectPath, isProject, agentId);
}

// 在指定项目下新建对话（项目下拉栏右侧的“新建对话”按钮）。
// agentId 为空时沿用当前智能体；默认空间只新建对话，不绑定项目。
async function newChatInProject(projectPath, isProject, agentId) {
    const prevSid = sessionId;
    if (agentId && agentId !== activeAgentId) {
        activeAgentId = agentId;
        localStorage.setItem('cow_active_agent', activeAgentId);
    }
    newChat(true);
    // 未保存编辑确认被取消时不会切换会话，此时不要改动原会话的项目绑定。
    if (sessionId === prevSid) return;
    const sid = sessionId;
    const aid = activeAgentId;
    if (isProject && projectPath) {
        await _bindProjectToSession(sid, aid, projectPath);
    }
}

// =====================================================================
// 多智能体对话
// =====================================================================

// The first checked Agent owns the conversation; the rest are invited as guests.
let _teamChatPicks = [];
let _teamChatProjectDir = '';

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

// 新对话创建后立即落库一条空会话记录，保证未发任何消息时
// 切换界面或刷新页面也能保留在项目列表中。
function _createSessionRecord(sid) {
    if (!sid) return Promise.resolve(null);
    return fetch('/api/sessions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sid }),
        // 页面在请求完成前刷新时也继续提交，确保空会话被保存。
        keepalive: true,
    }).then(r => r.json()).catch(() => null);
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
    // Persist the empty session first, then refresh the list so the new row
    // comes from the backend and survives a reload. An optimistic item still
    // covers the brief interval before the request settles.
    const newSid = sessionId;
    const ready = _createSessionRecord(newSid);
    if (optimistic) {
        ready.finally(() => loadSessionList(() => _addOptimisticSessionItem(newSid)));
    } else {
        ready.finally(() => loadSessionList());
    }
}

