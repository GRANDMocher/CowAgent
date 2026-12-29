/* Agent roster, detail drawer, avatars and core files.
   Split out of console.js. These are classic scripts sharing one global
   scope; see channel/web/README.md before changing the load order. */

// =====================================================================
// Agents
// =====================================================================
let agentCatalog = [];
let channelInstances = [];
let rosterRevision = '';
let defaultAgentId = localStorage.getItem('cow_default_agent') || 'default';
let selectedAdminAgentId = '';
let selectedCoreRevision = '';
// 右侧面板当前打开的是某个模拟用户的 USER.md（空表示未打开）。
let selectedUserProfileId = '';
let selectedUserProfileRevision = '';
let userProfileViewMode = 'edit';
let installedSkills = [];
let installedTools = [];
let selectedAgentCapTab = 'skills';
// What may follow a leading "@name"; keep in sync with _SEPARATORS in agent/team_addressing.py.
const MENTION_BOUNDARY = '(?=[\\s,，:：、。！？；!?;]|$)';

function findAgent(agentId) {
    return agentCatalog.find(a => a.id === agentId) || null;
}

// 每个智能体和分身都归属一个模拟用户（旧数据/未设置时归 Mocher）。
function agentOwnerId(agent) {
    return (agent && agent.user_id) || (typeof DEFAULT_USER_ID !== 'undefined' ? DEFAULT_USER_ID : 'HumanUserMocher');
}

function agentBelongsToCurrentUser(agent) {
    if (!agent) return false;
    if (typeof currentUserId !== 'function') return true;
    return agentOwnerId(agent) === currentUserId();
}

// 只有归属人能修改智能体或用它发起新对话。
function canModifyAgent(agent) {
    return agentBelongsToCurrentUser(agent);
}

// 每个模拟用户自带一个默认智能体 CowAgent（不可删除）；实例默认智能体也视为默认。
function agentIsDefaultForOwner(agent) {
    return !!agent && (!!agent.default_for_user || agent.id === defaultAgentId);
}

// 默认智能体与分身不能复制；其他普通智能体可复制到自己名下。
function canCopyAgent(agent) {
    if (!agent) return false;
    if (agentKind(agent) !== 'agent') return false;
    return !agentIsDefaultForOwner(agent);
}

function canUseAgent(agent) {
    if (!agent) return false;
    if (agentBelongsToCurrentUser(agent)) return true;
    return agentKind(agent) === 'agent';
}

// 协作清单保留他人的普通智能体，新对话的主智能体由 newChatOwnAgents 单独筛选。
function enabledAgents() {
    return agentCatalog.filter(a => a.enabled && canUseAgent(a));
}

// 当前用户所在的部门（通常只有一个；兼容脏数据里的多个）。
function currentUserDepartments() {
    if (typeof departmentCatalog === 'undefined') return [];
    const uid = typeof currentUserId === 'function' ? currentUserId() : '';
    if (!uid) return [];
    return departmentCatalog.filter(dept => Array.isArray(dept.members) && dept.members.includes(uid));
}

// “部门人员和智能体”中的人：当前用户所在部门的人员；不在部门时至少保留自己。
function departmentPeople() {
    const uid = typeof currentUserId === 'function' ? currentUserId() : '';
    const deptByMember = new Map();
    for (const dept of currentUserDepartments()) {
        for (const memberId of dept.members || []) {
            if (!deptByMember.has(memberId)) deptByMember.set(memberId, []);
            deptByMember.get(memberId).push(dept.name);
        }
    }
    const ids = Array.from(deptByMember.keys());
    if (uid && !ids.includes(uid)) ids.unshift(uid);
    return ids.map(id => {
        const user = (typeof userById === 'function' && userById(id)) || { id, name: id };
        const owned = agentCatalog.filter(agent => agentOwnerId(agent) === id);
        return {
            user,
            departments: deptByMember.get(id) || [],
            agents: owned.filter(agent => agentKind(agent) === 'agent'),
            avatars: owned.filter(agent => agentKind(agent) === 'avatar'),
        };
    });
}

// 当前部门人员名下的全部智能体与分身（即本页可见清单）。
function visibleAgentCatalog() {
    const result = [];
    for (const person of departmentPeople()) {
        result.push(...person.agents, ...person.avatars);
    }
    return result;
}

/* An uploaded avatar reuses the same URL every time, so the browser would keep
   serving the stale bytes. The roster revision only moves when the roster's
   *content* changes, and re-uploading over an existing image leaves the field as
   the same "image" token — so we stamp each successful upload with a fresh token
   here and prefer it, which forces the one re-fetch that shows the new picture. */
const avatarVersions = {};

/* How many muted discs the initials fallback cycles through. */
const AVATAR_TONES = 6;

/* Which disc an Agent gets. Keyed off the id alone, so a face never changes
   colour once the Agent exists, and so a draft in the create modal (no id yet)
   sits on the neutral tone instead of shifting as its name is typed. */
function avatarTone(agentId) {
    const key = String(agentId || '');
    let hash = 0;
    for (let i = 0; i < key.length; i++) hash = (hash * 31 + key.charCodeAt(i)) >>> 0;
    return hash % AVATAR_TONES;
}

/* The character an Agent is shown by when it has no picture. Array.from rather
   than [0] so an astral-plane character is taken whole instead of as half a
   surrogate pair; uppercased for latin, left alone for scripts without case. */
function avatarInitial(name) {
    return (Array.from(String(name || '').trim())[0] || '').toUpperCase();
}

/* Every Agent wears its own face: the image its owner uploaded, or a muted disc
   carrying the first character of its name. Initials rather than the product
   logo so a team is distinguishable at a glance, and low-saturation tones so a
   roster of them stays quiet.

   A null agent means the id no longer resolves - a conversation pinned to a
   since-deleted Agent. Fall back to the default Agent's face rather than an
   empty disc, so the deleted Agent visibly degrades to the default one. */
function agentAvatarHTML(agent, size) {
    const cls = `agent-avatar agent-avatar-${size || 32}`;
    if (!agent && defaultAgentId) {
        agent = findAgent(defaultAgentId);
    }
    if (agent && agent.avatar === 'image') {
        // Prefer the server's per-file token (avatar mtime): it changes on every
        // upload, so replacing a picture busts the cache even after a hard reload
        // when in-memory hints are gone and the roster revision hasn't moved.
        const v = avatarVersions[agent.id] || agent.avatar_rev || rosterRevision || agent.id;
        return `<img class="${cls}" src="/api/agents/${encodeURIComponent(agent.id)}/avatar?v=${encodeURIComponent(v)}" alt="">`;
    }
    // 默认智能体（含每个模拟用户自己的 CowAgent）没有上传图片时统一使用产品
    // 徽标，与其他智能体的首字母圆盘区分开。
    if (agentIsDefaultForOwner(agent)) {
        return `<img class="${cls}" src="/assets/logo.jpg" alt="">`;
    }
    const initial = avatarInitial(agent && (agent.name || agent.id));
    return `<span class="${cls} agent-avatar-tone-${avatarTone(agent && agent.id)}">${escapeHtml(initial)}</span>`;
}

/* Repaint the faces on bubbles already on screen. Bubbles are rendered once and
   left alone, so an avatar changed in Settings would otherwise keep showing the
   old picture in the open conversation until reload. Each bot bubble remembers
   its speaker; the loading indicator follows the active Agent. */
function refreshBubbleAvatars() {
    const container = document.getElementById('chat-messages');
    if (!container) return;
    container.querySelectorAll('.bot-face').forEach(face => {
        const group = face.closest('.bot-message-group');
        // A bubble knows its speaker; the loading indicator (no group) tracks the
        // active Agent, the only one that can be mid-reply in a solo chat.
        const id = (group && group.dataset.speakerAgent) || activeAgentId;
        face.innerHTML = agentAvatarHTML(findAgent(id), 32);
    });
}

// Derive the ascii slug from a name, or '' when there is no ascii to work with
// (e.g. a name written in Chinese). Callers fall back to randomAgentId().
function slugAgentId(name) {
    return String(name || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32);
}

// A generated id taken by another Agent gets a numbered suffix.
function freeAgentId(base) {
    if (!base || !findAgent(base)) return base;
    for (let n = 2; ; n++) {
        const id = `${base.slice(0, 28)}-${n}`;
        if (!findAgent(id)) return id;
    }
}

// An id for a name that yields no slug.
function randomAgentId() {
    return 'agent-' + Math.random().toString(36).slice(2, 8);
}

let codexToolMode = 'native';

function loadAgentCatalog() {
    // 部门人员名单依赖用户清单与部门清单；直接打开智能体页时也要先拉取。
    const usersReady = (typeof userCatalogLoaded !== 'undefined' && !userCatalogLoaded
            && typeof loadUserCatalog === 'function')
        ? Promise.resolve(loadUserCatalog()).catch(() => {})
        : Promise.resolve();
    const departmentsReady = typeof ensureDepartmentCatalog === 'function'
        ? Promise.resolve(ensureDepartmentCatalog(true)).catch(() => {})
        : Promise.resolve();
    return Promise.all([usersReady, departmentsReady])
        .then(() => fetch('/api/agents'))
        .then(r => r.json())
        .then(data => {
            if (data.status !== 'success') throw new Error(data.message || 'Failed to load Agents');
            agentCatalog = data.agents || [];
            codexToolMode = data.codex_tool_mode || 'native';
            restoreEngineChecks(data.engine_checks || {});
            channelInstances = data.channel_instances || [];
            rosterRevision = data.revision || '';
            defaultAgentId = data.default_agent_id || (agentCatalog[0] && agentCatalog[0].id) || 'default';
            localStorage.setItem('cow_default_agent', defaultAgentId);
            // The default Agent leads every list it appears in — menus, the grid,
            // the memory picker — so its position never depends on load order.
            agentCatalog.sort((a, b) => (b.id === defaultAgentId) - (a.id === defaultAgentId));
            const enabled = enabledAgents();
            if (!enabled.some(a => a.id === activeAgentId)) {
                activeAgentId = defaultAgentId;
                localStorage.setItem('cow_active_agent', activeAgentId);
            }
            const visible = visibleAgentCatalog();
            if (selectedAdminAgentId && !visible.some(a => a.id === selectedAdminAgentId)) {
                selectedAdminAgentId = '';
            }
            renderAgentsGrid();
            if (selectedAdminAgentId) renderAgentDetail();
            // 右侧正在看某个人的 USER.md 时保持打开，不要因为清单刷新被关掉。
            else if (!selectedUserProfileId) closeAgentDetail();
            renderComposerIdentity();
            syncMemoryAgentSelection();
            renderMemoryAgentSelect();
            // A name or avatar may have changed; keep faces already on screen in
            // sync with the roster instead of only new bubbles.
            refreshBubbleAvatars();
            return data;
        })
        .catch(err => {
            const status = document.getElementById('agent-editor-status');
            if (status) status.textContent = err.message;
        });
}

// A roster entry is either a regular Agent or the user's own digital twin.
// Older configs have no kind field and are all regular Agents.
function agentKind(agent) {
    return agent && agent.kind === 'avatar' ? 'avatar' : 'agent';
}

const agentGroupCollapsed = {
    people: localStorage.getItem('cow_agents_group_people_collapsed') === '1',
};
const AGENT_PERSON_EXPANDED_KEY = 'cow_agents_people_expanded';

function applyAgentGroupState(kind) {
    const group = document.getElementById(`agents-group-${kind}`);
    if (!group) return;
    const collapsed = !!agentGroupCollapsed[kind];
    group.classList.toggle('collapsed', collapsed);
    group.querySelector('.agents-group-caret')?.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
}

function toggleAgentGroup(kind) {
    if (!(kind in agentGroupCollapsed)) return;
    agentGroupCollapsed[kind] = !agentGroupCollapsed[kind];
    localStorage.setItem(`cow_agents_group_${kind}_collapsed`, agentGroupCollapsed[kind] ? '1' : '0');
    applyAgentGroupState(kind);
}

function _departmentPersonExpandedState() {
    try {
        const raw = JSON.parse(localStorage.getItem(AGENT_PERSON_EXPANDED_KEY) || '{}');
        return raw && typeof raw === 'object' ? raw : {};
    } catch (_) {
        return {};
    }
}

function isDepartmentPersonExpanded(userId) {
    return !!_departmentPersonExpandedState()[userId];
}

function setDepartmentPersonExpanded(userId, expanded) {
    const state = _departmentPersonExpandedState();
    state[userId] = !!expanded;
    try { localStorage.setItem(AGENT_PERSON_EXPANDED_KEY, JSON.stringify(state)); } catch (_) { /* 隐私模式 */ }
}

function toggleDepartmentPerson(userId) {
    setDepartmentPersonExpanded(userId, !isDepartmentPersonExpanded(userId));
    renderAgentsGrid();
}

function agentRosterCardHTML(agent) {
    const selected = agent.id === selectedAdminAgentId;
    const desc = (agent.description || '').trim();
    const own = agentBelongsToCurrentUser(agent);
    // 状态徽标固定在右上角，和其他卡片保持同样高度。
    let corner = '';
    if (agentIsDefaultForOwner(agent)) {
        corner = `<span class="agent-card-badge agent-chip-on">${escapeHtml(t('agents_default'))}</span>`;
    } else if (!agent.enabled) {
        corner = `<span class="agent-card-badge">${escapeHtml(t('agents_archived'))}</span>`;
    } else if (!own && agentKind(agent) === 'avatar') {
        corner = `<span class="agent-card-badge">${escapeHtml(t('agents_unusable'))}</span>`;
    }
    return `<div class="agent-card${selected ? ' selected' : ''}${agent.enabled ? '' : ' archived'}" onclick="openAgentDetail('${escapeHtml(agent.id)}')">
        ${corner}
        <div class="agent-card-top">
            ${agentAvatarHTML(agent, 32)}
            <div class="min-w-0 flex-1">
                <div class="agent-card-name truncate">${escapeHtml(agent.name)}${agent.engine
                    ? `<span class="agent-engine-tag" data-tooltip="${escapeHtml(t('agents_engine_external'))}">${engineCardDot(agent)}${escapeHtml(engineLabel(agent.engine))}</span>`
                    : ''}</div>
                <div class="agent-card-desc">${desc ? escapeHtml(desc) : `<span class="agent-card-desc-empty">${escapeHtml(t('agents_no_desc'))}</span>`}</div>
            </div>
        </div>
    </div>`;
}

function renderDepartmentPersonHTML(person, meId) {
    const { user, departments, agents, avatars } = person;
    const isMe = user.id === meId;
    const expanded = isDepartmentPersonExpanded(user.id);
    const total = agents.length + avatars.length;
    const initial = typeof avatarInitial === 'function' ? avatarInitial(user.name || user.id) : '';
    const deptText = departments.length
        ? departments.join('、')
        : t('agents_person_department_none');
    const renderSubGroup = (titleKey, items) => {
        if (!items.length) return '';
        return `<div class="agents-person-group">
            <div class="agents-person-group-title">${escapeHtml(t(titleKey))}<span class="agents-group-count">${items.length}</span></div>
            <div class="agents-grid">${items.map(agentRosterCardHTML).join('')}</div>
        </div>`;
    };
    const body = renderSubGroup('agents_group_agents', agents)
        + renderSubGroup('agents_group_avatars', avatars);
    const infoRow = (labelKey, valueHtml) => `<div class="agents-person-info-row">
            <span class="agents-person-info-label">${escapeHtml(t(labelKey))}</span>
            <span class="agents-person-info-value">${valueHtml}</span>
        </div>`;
    const profileActive = selectedUserProfileId === user.id;
    return `<section class="agents-person${isMe ? ' is-me' : ''}${expanded ? ' expanded' : ''}" data-person-id="${escapeHtml(user.id)}">
        <div class="agents-person-head">
            <button type="button" class="agents-person-toggle" onclick="toggleDepartmentPerson('${escapeHtml(user.id)}')"
                    aria-expanded="${expanded ? 'true' : 'false'}">
                <i class="fas fa-chevron-down agents-person-caret"></i>
                <span class="agents-person-avatar">${initial ? escapeHtml(initial) : '<i class="fas fa-user"></i>'}</span>
                <span class="agents-person-main">
                    <span class="agents-person-name">${escapeHtml(user.name || user.id)}${isMe ? `<span class="agents-me-badge">${escapeHtml(t('departments_me'))}</span>` : ''}</span>
                    <span class="agents-person-sub">${escapeHtml(deptText)}</span>
                </span>
                <span class="agents-person-count">${total}</span>
            </button>
            <button type="button" class="agents-person-profile-btn${profileActive ? ' active' : ''}"
                    onclick="openUserProfile('${escapeHtml(user.id)}')"
                    data-tooltip="${escapeHtml(t('agents_user_profile_edit'))}" data-tip-float
                    aria-label="${escapeHtml(t('agents_user_profile_edit'))}">USER.md</button>
        </div>
        <div class="agents-person-body">
            <div class="agents-person-info">
                ${infoRow('agents_person_name', escapeHtml(user.name || user.id))}
                ${infoRow('agents_person_id', `<span class="font-mono">${escapeHtml(user.id)}</span>`)}
                ${infoRow('agents_person_department', escapeHtml(deptText))}
                ${infoRow('agents_person_assets', escapeHtml(t('agents_person_assets_count').replace('{agents}', String(agents.length)).replace('{avatars}', String(avatars.length))))}
            </div>
            ${body || `<div class="agents-person-empty">${escapeHtml(t('agents_person_empty'))}</div>`}
        </div>
    </section>`;
}

function renderAgentsGrid() {
    const list = document.getElementById('agents-grid');
    if (!list) return;
    const people = departmentPeople();
    const count = document.getElementById('agents-group-people-count');
    if (count) count.textContent = String(people.length);
    const subtitle = document.getElementById('agents-dept-subtitle');
    if (subtitle) {
        const names = currentUserDepartments().map(dept => dept.name);
        subtitle.textContent = names.length ? names.join('、') : t('agents_no_department');
        subtitle.title = names.length ? '' : t('agents_no_department_hint');
    }
    applyAgentGroupState('people');
    if (!people.length) {
        list.innerHTML = `<div class="agents-people-empty">
            <div class="agents-people-empty-title">${escapeHtml(t('agents_no_department'))}</div>
            <div class="agents-people-empty-hint">${escapeHtml(t('agents_no_department_hint'))}</div>
        </div>`;
        return;
    }
    const meId = typeof currentUserId === 'function' ? currentUserId() : '';
    list.innerHTML = people.map(person => renderDepartmentPersonHTML(person, meId)).join('');
}

function openAgentDetail(agentId) {
    const agent = findAgent(agentId);
    if (!agent) return;
    // 自动展开所属人员，方便在左侧列表里看到当前选中的智能体或分身。
    const ownerId = agentOwnerId(agent);
    if (!isDepartmentPersonExpanded(ownerId)
            && departmentPeople().some(person => person.user.id === ownerId)) {
        setDepartmentPersonExpanded(ownerId, true);
    }
    selectedAdminAgentId = agentId;
    selectedUserProfileId = '';
    selectedUserProfileRevision = '';
    _setAgentDetailMode('agent');
    document.getElementById('agent-detail')?.classList.remove('hidden');
    renderAgentsGrid();
    renderAgentDetail();
    // Reset the core-file picker to a clean state per Agent, rather than
    // carrying over whichever file/view mode was left selected for the
    // previous one. A twin opens on AVATAR.md instead of AGENT.md.
    const fileDd = document.getElementById('agent-core-file');
    if (fileDd) fileDd._ddValue = agentKind(agent) === 'avatar' ? 'AVATAR.md' : 'AGENT.md';
    setAgentCoreViewMode('edit');
    loadAgentCoreFile();
    // Hidden capabilities load on tab selection. Refresh only when switching
    // agents with the pane already open.
    if (document.querySelector('.agent-detail-tab.active[data-tab="skills"]')) {
        renderAgentCapabilityPane();
    }
    // The model picker is drawn from the same catalog the composer uses, which
    // depends on which providers have keys. Re-render once it has arrived.
    if (!_sessCfg) refreshSessionSettings().then(() => {
        if (selectedAdminAgentId === agentId) renderAgentDetail();
    });
}

function closeAgentDetail() {
    selectedAdminAgentId = '';
    selectedUserProfileId = '';
    selectedUserProfileRevision = '';
    const detail = document.getElementById('agent-detail');
    if (detail) {
        detail.classList.add('hidden');
        // The empty pane's placeholder text (desktop two-pane layout).
        detail.setAttribute('data-empty-label', t('agents_select_hint'));
    }
    renderAgentsGrid();
}

function selectAgentDetailTab(tab) {
    document.querySelectorAll('.agent-detail-tab').forEach(el => {
        el.classList.toggle('active', el.dataset.tab === tab);
    });
    ['profile', 'skills', 'files'].forEach(name => {
        document.getElementById(`agent-detail-${name}`)?.classList.toggle('hidden', name !== tab);
    });
    if (tab === 'skills') renderAgentCapabilityPane();
    if (tab === 'files') loadAgentCoreFile();
}

function selectAgentCapTab(tab) {
    if (!['skills', 'tools'].includes(tab)) tab = 'skills';
    selectedAgentCapTab = tab;
    renderAgentCapabilityPane();
}

// The capability pane has two sub-tabs: skills (shared library selection) and
// tools (built-in tools this Agent may call). Hide tools when the SDK owns execution.
function renderAgentCapabilityPane() {
    const agent = findAgent(selectedAdminAgentId);
    if (!agent) return;
    const external = !!agent.engine && !(agent.engine.preset === 'codex' && codexToolMode === 'cowagent');
    const toolsTab = document.getElementById('agent-cap-tab-tools');
    if (toolsTab) toolsTab.classList.toggle('hidden', external);
    if (external && selectedAgentCapTab === 'tools') selectedAgentCapTab = 'skills';
    const tab = selectedAgentCapTab;
    document.querySelectorAll('.agent-cap-tab').forEach(el => {
        el.classList.toggle('active', el.dataset.cap === tab);
    });
    document.getElementById('agent-detail-cap-skills')?.classList.toggle('hidden', tab !== 'skills');
    document.getElementById('agent-detail-cap-tools')?.classList.toggle('hidden', tab !== 'tools');
    if (tab === 'tools') renderAgentToolsPane();
    else renderAgentSkillsPane();
}

// A field label followed by a small info icon whose help shows on hover, so a
// form stays compact instead of carrying a paragraph of hint under every field.
// The tip text may contain \n to force a line break (e.g. one line per option
// of a shared/own choice) — rendered via the popup's `white-space: pre-line`.
function fieldLabelWithTip(label, tip) {
    return `<div class="agent-field-label-row">
        <label class="agent-field-label">${escapeHtml(label)}</label>
        <span class="agent-field-tip" data-tip="${escapeHtml(tip)}"><i class="fas fa-circle-info"></i></span>
    </div>`;
}

// Single popup instance fixed to <body>, positioned relative to whichever
// .agent-field-tip is hovered. Living outside every drawer/modal means it is
// never clipped by an ancestor's `overflow: auto` (unlike a CSS ::after would
// be inside the scrolling Agent detail pane).
let _fieldTipEl = null;
let _fieldTipIcon = null;  // which icon the popup currently belongs to
function _ensureFieldTipEl() {
    if (!_fieldTipEl) {
        _fieldTipEl = document.createElement('div');
        _fieldTipEl.className = 'agent-tip-popup';
        document.body.appendChild(_fieldTipEl);
    }
    return _fieldTipEl;
}

function _showFieldTip(iconEl) {
    const tip = iconEl.dataset.tip;
    if (!tip) return;
    // Already showing for this icon: don't re-measure/re-animate. Moving the
    // cursor from the <span> onto its own <i> would otherwise re-trigger the
    // whole show sequence and make the tip visibly flicker.
    if (_fieldTipIcon === iconEl && _fieldTipEl && _fieldTipEl.classList.contains('show')) return;
    _fieldTipIcon = iconEl;
    const popup = _ensureFieldTipEl();
    popup.textContent = tip;
    popup.classList.remove('show');
    popup.style.left = '0px';
    popup.style.top = '0px';
    // Measure after layout so width/height reflect the actual (possibly
    // multi-line) content before we clamp it into the viewport.
    requestAnimationFrame(() => {
        const rect = iconEl.getBoundingClientRect();
        const pw = popup.offsetWidth, ph = popup.offsetHeight;
        let left = rect.left + rect.width / 2 - pw / 2;
        const margin = 8;
        left = Math.max(margin, Math.min(left, window.innerWidth - pw - margin));
        let top = rect.top - ph - 8;
        let arrowTop = false;
        if (top < margin) { top = rect.bottom + 8; arrowTop = true; } // flip below if clipped above
        popup.style.left = `${left}px`;
        popup.style.top = `${top}px`;
        popup.style.setProperty('--tip-arrow-x', `${rect.left + rect.width / 2 - left}px`);
        popup.classList.toggle('tip-arrow-top', arrowTop);
        popup.classList.add('show');
    });
}

function _hideFieldTip() {
    // Bound to every scroll: avoid a no-op class write that wakes the Tailwind runtime.
    if (_fieldTipEl && _fieldTipEl.classList.contains('show')) _fieldTipEl.classList.remove('show');
    _fieldTipIcon = null;
}

document.addEventListener('mouseover', (e) => {
    const icon = e.target.closest ? e.target.closest('.agent-field-tip') : null;
    if (icon) _showFieldTip(icon);
});
document.addEventListener('mouseout', (e) => {
    const icon = e.target.closest ? e.target.closest('.agent-field-tip') : null;
    if (!icon) return;
    // mouseout fires when moving between the icon's own children (span -> <i>).
    // Only hide when the cursor actually leaves this icon's subtree, i.e. the
    // element it moved to isn't inside the same .agent-field-tip.
    const to = e.relatedTarget;
    if (to && icon.contains(to)) return;
    _hideFieldTip();
});
document.addEventListener('scroll', _hideFieldTip, true);

function copyAgentId(agentId, btn) {
    copyToClipboard(agentId).then(() => {
        const icon = btn.querySelector('i');
        icon.className = 'fas fa-check';
        setTimeout(() => { icon.className = 'far fa-copy'; }, 1200);
    }).catch(() => {});
}

function renderAgentDetail() {
    const agent = findAgent(selectedAdminAgentId);
    const identity = document.getElementById('agent-detail-identity');
    const profile = document.getElementById('agent-detail-profile');
    if (!agent || !identity || !profile) return;
    const canModify = canModifyAgent(agent);
    const canCopy = canCopyAgent(agent);
    const isAvatar = agentKind(agent) === 'avatar';
    const isDefault = agent.id === defaultAgentId;
    const external = !!agent.engine;
    const ownerText = typeof userLabel === 'function' ? userLabel(agentOwnerId(agent)) : agentOwnerId(agent);
    // 核心文件读写控件随归属切换：只读时隐藏保存按钮并锁定编辑器。
    const coreEditor = document.getElementById('agent-core-editor');
    if (coreEditor) coreEditor.readOnly = !canModify;
    document.getElementById('agent-save-core-btn')?.classList.toggle('hidden', !canModify);
    identity.innerHTML = `
        ${agentAvatarHTML(agent, 56)}
        <div class="min-w-0">
            <div class="flex items-center gap-2 min-w-0">
                <div class="text-lg font-semibold text-slate-800 dark:text-slate-100 truncate">${escapeHtml(agent.name)}</div>
                ${!canModify ? `<span class="agent-chip flex-shrink-0">${escapeHtml(t('agents_readonly_badge'))}</span>` : ''}
            </div>
            <div class="flex items-center gap-1 text-xs text-slate-400 min-w-0">
                <span class="font-mono truncate">ID: ${escapeHtml(agent.id)}</span>
                <button type="button" class="flex-shrink-0 p-0.5 hover:text-slate-600 dark:hover:text-slate-300 cursor-pointer"
                        onclick="copyAgentId('${escapeHtml(agent.id)}', this)" data-tooltip="${escapeHtml(t('agents_copy_id'))}" data-tip-float>
                    <i class="far fa-copy"></i>
                </button>
            </div>
        </div>`;
    if (!canModify) {
        const modelText = external
            ? engineLabel(agent.engine)
            : (agent.model || t('agents_model_follows_global'));
        const notice = t(isAvatar ? 'agents_readonly_hint_avatar' : 'agents_readonly_hint_agent');
        profile.innerHTML = `
            <div class="agent-readonly-note">
                <i class="fas fa-lock"></i>
                <span>${escapeHtml(notice)}</span>
            </div>
            <div class="agent-field">
                <label class="agent-field-label">${escapeHtml(t('agents_avatar'))}</label>
                <div class="agent-avatar-picker">
                    <div class="agent-avatar-picker-preview">${agentAvatarHTML(agent, 56)}</div>
                </div>
            </div>
            <div class="agent-field">
                <label class="agent-field-label">${escapeHtml(t('agents_name'))}</label>
                <div class="agent-input-locked">${escapeHtml(agent.name)}</div>
            </div>
            <div class="agent-field">
                <label class="agent-field-label">${escapeHtml(t('agents_owner'))}</label>
                <div class="agent-input-locked">${escapeHtml(ownerText)}</div>
            </div>
            <div class="agent-field">
                <label class="agent-field-label">${escapeHtml(t('agents_description'))}</label>
                <div class="agent-input-locked agent-readonly-text">${escapeHtml((agent.description || '').trim() || t('agents_no_desc'))}</div>
            </div>
            <div class="agent-field">
                <label class="agent-field-label">${escapeHtml(t(external ? 'agents_engine' : 'agents_model'))}</label>
                <div class="agent-input-locked">${escapeHtml(modelText)}</div>
            </div>
            ${canCopy ? `<div class="agent-detail-actions">
                <button type="button" onclick="copyAgentToMine('${escapeHtml(agent.id)}')" class="agent-btn agent-btn-ghost">${escapeHtml(t('agents_copy_agent'))}</button>
            </div>` : ''}
            <div id="agent-profile-status" class="agent-field-hint mt-3"></div>`;
        paintAgentSavedFlash();
        return;
    }
    const runtimeFields = `
        <div class="agent-field">
            ${fieldLabelWithTip(t('agents_engine'), t('agents_engine_hint'))}
            ${engineDropdownHTML('agent-edit-engine-preset')}
            <div id="agent-edit-builtin-hint" class="agent-field-hint hidden">${escapeHtml(t('agents_engine_to_builtin_hint'))}</div>
        </div>
        <div class="agent-engine-settings${external ? '' : ' hidden'}" id="agent-edit-engine-settings">
            ${engineFormHTML('agent-edit', agent.engine || { own_memory: true })}
        </div>
        <div id="agent-edit-api" class="agent-field${external ? ' hidden' : ''}">
            <label class="agent-field-label">${escapeHtml(t('agents_model'))}</label>
            ${isDefault
                ? `<div class="agent-input-locked">${escapeHtml(t('agents_model_follows_global'))}</div>
                   <p class="agent-field-hint">${escapeHtml(t('agents_model_default_hint'))}</p>`
                : `<div id="agent-edit-model" class="cfg-dropdown" tabindex="0">
                       <div class="cfg-dropdown-selected">
                           <span class="cfg-dropdown-text">--</span>
                           <i class="fas fa-chevron-down cfg-dropdown-arrow"></i>
                       </div>
                       <div class="cfg-dropdown-menu"></div>
                   </div>`}
        </div>`;
    const descPlaceholderKey = agentKind(agent) === 'avatar'
        ? 'agents_avatar_description_placeholder'
        : 'agents_description_placeholder';
    profile.innerHTML = `
        <div class="agent-field">
            <label class="agent-field-label">${escapeHtml(t('agents_avatar'))}</label>
            <div id="agent-edit-avatar" class="agent-avatar-picker"></div>
        </div>
        <div class="agent-field">
            <label class="agent-field-label">${escapeHtml(t('agents_name'))}</label>
            <input id="agent-edit-name" value="${escapeHtml(agent.name)}" class="agent-input">
        </div>
        <div class="agent-field">
            <label class="agent-field-label">${escapeHtml(t('agents_owner'))}</label>
            <div class="agent-input-locked">${escapeHtml(ownerText)}</div>
        </div>
        <div class="agent-field">
            ${fieldLabelWithTip(t('agents_description'), t('agents_description_hint'))}
            <textarea id="agent-edit-description" rows="4"
                   placeholder="${escapeHtml(t(descPlaceholderKey))}"
                   class="agent-input agent-textarea">${escapeHtml(agent.description || '')}</textarea>
        </div>
        ${runtimeFields}
        <div class="agent-detail-actions">
            <button type="button" onclick="saveAgentProfile()" class="agent-btn agent-btn-primary">${escapeHtml(t('save'))}</button>
            <button type="button" onclick="startChatWithAgent('${escapeHtml(agent.id)}')" class="agent-btn agent-btn-ghost" ${agent.enabled ? '' : 'disabled'}>${escapeHtml(t('agents_chat'))}</button>
            ${isDefault || agent.default_for_user ? '' : `<button type="button" onclick="deleteAgent('${escapeHtml(agent.id)}')" class="agent-btn agent-btn-danger agent-detail-delete">${escapeHtml(t('agents_delete'))}</button>`}
        </div>
        <div id="agent-profile-status" class="agent-field-hint mt-3"></div>`;

    renderAvatarPicker('agent-edit-avatar', agent, (file) => uploadAgentAvatar(agent.id, file));

    initEngineForm('agent-edit', agent.engine, agent.id, onEditEngineChange, !external, true);
    if (!isDefault) {
        const dd = document.getElementById('agent-edit-model');
        const opts = agentModelDropdownOptions();
        const current = agent.model ? `${agent.bot_type || ''}|${agent.model}` : '';
        initDropdown(dd, opts, current, () => {}, { placeholder: t('agents_model_follows_global') });
    }
    // A save may re-render this pane several times; re-apply an in-flight
    // "saved" confirmation so it survives instead of being wiped.
    paintAgentSavedFlash();
}

/* A live preview beside an upload button, in the page's own styling rather than
   a raw file input. The default is the Agent's initial; uploading swaps it for
   the chosen image. `onUpload` may be null when the Agent does not exist yet
   (the create modal), leaving just the preview. */
function renderAvatarPicker(containerId, agent, onUpload) {
    const box = document.getElementById(containerId);
    if (!box) return;
    box.innerHTML = `
        <div class="agent-avatar-picker-preview">${agentAvatarHTML(agent, 56)}</div>
        <div class="agent-avatar-picker-body">
            ${onUpload ? `<button type="button" class="agent-avatar-upload">
                <i class="fas fa-arrow-up-from-bracket"></i><span>${escapeHtml(t('agents_avatar_upload'))}</span>
                <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden>
            </button>` : ''}
        </div>`;
    const upload = box.querySelector('.agent-avatar-upload');
    if (upload && onUpload) {
        const input = upload.querySelector('input');
        upload.addEventListener('click', () => input.click());
        input.addEventListener('change', () => onUpload(input.files && input.files[0]));
    }
}

/* Flattened for the styled dropdown: one row per model, its provider carried in
   the value (a model asked of the wrong vendor is an error), its brand shown as
   a dim hint. The first row clears the choice back to the configured model. */
function agentModelDropdownOptions() {
    const opts = [{ value: '', label: t('agents_model_follows_global') }];
    const providers = (_sessCfg && _sessCfg.model && _sessCfg.model.providers) || [];
    providers.forEach(p => {
        if (p.id === 'sdk') return; // Chosen in the engine dropdown.
        (p.models || []).forEach(m => {
            opts.push({ value: `${p.id}|${m}`, label: m, hint: localizedLabel(p.label) });
        });
    });
    return opts;
}

// Persist an Agent's capability selection (skills or tools). Writes are
// serialized per Agent+field and coalesce to the latest desired state, so
// ticking several boxes quickly sends them in order (each with the revision
// the previous one returned) instead of racing and tripping the stale-roster
// guard. No catalog reload happens, so the grid, composer and avatars never
// flicker and the checkboxes never jump.
//   null  -> use every item (the "select all" state, future additions included)
//   [...] -> exactly this subset ([] means none)
const _capabilitySaveState = {};  // "agentId:field" -> { inflight, pending }

function saveAgentCapability(agent, field, value) {
    if (!agent || !canModifyAgent(agent)) return;
    agent[field] = value;  // optimistic; the pane already reflects it
    const key = `${agent.id}:${field}`;
    const st = _capabilitySaveState[key] || (_capabilitySaveState[key] = { inflight: false, pending: undefined });
    if (st.inflight) { st.pending = value; return; }  // newest wins; drop stale intermediate
    st.inflight = true;
    fetch('/api/agents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            action: 'update',
            id: agent.id,
            revision: rosterRevision,
            user_id: typeof currentUserId === 'function' ? currentUserId() : undefined,
            [field]: value,
        }),
    }).then(r => r.json()).then(data => {
        if (data.status === 'success') {
            if (data.revision) rosterRevision = data.revision;
        } else {
            const status = document.getElementById('agent-editor-status');
            if (status) status.textContent = data.message || 'Update failed';
        }
    }).catch(() => {}).then(() => {
        st.inflight = false;
        if (st.pending !== undefined) {
            const next = st.pending;
            st.pending = undefined;
            saveAgentCapability(agent, field, next);  // flush the latest queued state
        }
    });
}

// One-click "select all / clear all" for a capability pane. `allChecked` is the
// live state of the row checkboxes; the label names the action a click takes.
function capabilityActionHtml(allChecked) {
    const labelKey = allChecked ? 'agents_cap_clear_all' : 'agents_cap_select_all';
    return `<button type="button" class="agent-cap-action">${escapeHtml(t(labelKey))}</button>`;
}

// Resolve the checkbox list of a capability pane into the stored value:
// every row ticked collapses back to null ("all", so later additions count), an
// empty or partial pick is the explicit list of ticked names. Disabled rows
// (globally closed skills) are not selectable and never count towards "all".
function capabilitySelectionValue(pane, itemSelector) {
    const usable = pane.querySelectorAll(`${itemSelector}:not(:disabled)`);
    const total = usable.length;
    const names = Array.from(usable)
        .filter(el => el.checked)
        .map(el => el.value);
    return total > 0 && names.length === total ? null : names;
}

function renderAgentSkillsPane() {
    const pane = document.getElementById('agent-detail-cap-skills');
    const agent = findAgent(selectedAdminAgentId);
    if (!pane || !agent) return;
    const readonly = !canModifyAgent(agent);
    const render = () => {
        const all = agent.skills == null;
        const picked = new Set(all ? [] : agent.skills);
        const list = installedSkills || [];
        // 全局“能力”页关闭的技能在智能体这里不可再勾选，置灰展示。
        const usableList = list.filter(s => s.enabled !== false);
        const everyChecked = usableList.length > 0
            && usableList.every(s => all || picked.has(s.name || s.id));
        pane.innerHTML = `
            <div class="flex items-center justify-between gap-3 mb-3">
                <p class="text-xs text-slate-400">${escapeHtml(t(readonly ? 'agents_readonly_cap' : 'agents_skills_pick'))}</p>
                ${readonly ? '' : capabilityActionHtml(everyChecked)}
            </div>
            ${list.length ? list.map(skill => {
                const name = skill.name || skill.id;
                const usable = skill.enabled !== false;
                // 已关闭的技能保持未勾选且禁用，不会进入保存的选择列表。
                const checked = usable && (all || picked.has(name));
                const disabled = readonly || !usable;
                return `<label class="agent-skill-row${usable ? '' : ' is-disabled'}"${usable ? '' : ` title="${escapeHtml(t('agents_skill_disabled_hint'))}"`}>
                    <input type="checkbox" class="agent-skill-item" value="${escapeHtml(name)}" ${checked ? 'checked' : ''}${disabled ? ' disabled' : ''}>
                    <div>
                        <div class="text-sm text-slate-700 dark:text-slate-200">${escapeHtml(skill.display_name || name)}</div>
                        <div class="text-xs text-slate-400">${escapeHtml(skill.display_description || skill.description || '')}</div>
                    </div>
                </label>`;
            }).join('') : `<p class="text-sm text-slate-400">${escapeHtml(t('agents_skills_empty'))}</p>`}`;
        if (!readonly) {
            pane.querySelector('.agent-cap-action')?.addEventListener('click', () => {
                // One click flips between all (null) and none ([]). Individual rows
                // stay editable afterwards, so a mostly-off pick starts from [] and
                // a mostly-on pick starts from null with a single untick.
                saveAgentCapability(agent, 'skills', everyChecked ? [] : null);
                render();  // repaint in place — no page-wide reload, no flicker
            });
            pane.querySelectorAll('.agent-skill-item').forEach(box => {
                box.addEventListener('change', () => {
                    saveAgentCapability(agent, 'skills', capabilitySelectionValue(pane, '.agent-skill-item'));
                    render();
                });
            });
        }
    };
    // Paint at once from what we already have, then always re-read the library:
    // a skill added on the Capabilities page must show here without a full page
    // reload, and a one-shot cache would keep serving the list captured the
    // first time this pane was opened.
    if (installedSkills.length) render();
    const agentId = agent.id;
    fetch('/api/skills').then(r => r.json()).then(data => {
        // A slow reply must not repaint the pane after the user switched Agent.
        if (selectedAdminAgentId !== agentId) return;
        installedSkills = data.skills || [];
        render();
    }).catch(() => {
        if (!installedSkills.length) {
            pane.innerHTML = `<p class="text-sm text-slate-400">${escapeHtml(t('agents_skills_empty'))}</p>`;
        }
    });
}

// Tools tab: built-in tools this Agent may call. Same stored shape as skills:
// null = all of them, an array = explicit subset, [] = none.
function renderAgentToolsPane() {
    const pane = document.getElementById('agent-detail-cap-tools');
    const agent = findAgent(selectedAdminAgentId);
    if (!pane || !agent) return;
    const readonly = !canModifyAgent(agent);
    const render = () => {
        const all = agent.tools == null;
        const picked = new Set(all ? [] : agent.tools);
        const list = installedTools || [];
        // 全局能力页关闭的工具在智能体这里不可再勾选，置灰展示。
        const usableList = list.filter(tool => tool.enabled !== false);
        const everyChecked = usableList.length > 0
            && usableList.every(tool => all || picked.has(tool.name));
        pane.innerHTML = `
            <div class="flex items-center justify-between gap-3 mb-3">
                <p class="text-xs text-slate-400">${escapeHtml(t(readonly ? 'agents_readonly_cap' : 'agents_tools_pick'))}</p>
                ${readonly ? '' : capabilityActionHtml(everyChecked)}
            </div>
            ${list.length
                ? list.map(tool => {
                    const name = tool.name;
                    const usable = tool.enabled !== false;
                    // 已关闭的工具保持未勾选且禁用，不会进入保存的选择列表。
                    const checked = usable && (all || picked.has(name));
                    const disabled = readonly || !usable;
                    return `<label class="agent-skill-row${usable ? '' : ' is-disabled'}"${usable ? '' : ` title="${escapeHtml(t('agents_tool_disabled_hint'))}"`}>
                        <input type="checkbox" class="agent-tool-item" value="${escapeHtml(name)}" ${checked ? 'checked' : ''}${disabled ? ' disabled' : ''}>
                        <div>
                            <div class="text-sm text-slate-700 dark:text-slate-200 font-mono">${escapeHtml(name)}</div>
                            <div class="text-xs text-slate-400">${escapeHtml(tool.description || '')}</div>
                        </div>
                    </label>`;
                }).join('')
                : `<p class="text-sm text-slate-400">${escapeHtml(t('agents_tools_empty'))}</p>`}`;
        if (!readonly) {
            pane.querySelector('.agent-cap-action')?.addEventListener('click', () => {
                saveAgentCapability(agent, 'tools', everyChecked ? [] : null);
                render();
            });
            pane.querySelectorAll('.agent-tool-item').forEach(box => {
                box.addEventListener('change', () => {
                    saveAgentCapability(agent, 'tools', capabilitySelectionValue(pane, '.agent-tool-item'));
                    render();
                });
            });
        }
    };
    // Paint from cache first, then refresh: the tool list is cheap to re-read
    // and must not go stale if availability changed.
    if (installedTools.length) render();
    const agentId = agent.id;
    fetch('/api/tools').then(r => r.json()).then(data => {
        if (selectedAdminAgentId !== agentId) return;
        if (data.status !== 'success') throw new Error('tools');
        installedTools = data.tools || [];
        render();
    }).catch(() => {
        if (!installedTools.length) {
            pane.innerHTML = `<p class="text-sm text-slate-400">${escapeHtml(t('agents_tools_empty'))}</p>`;
        }
    });
}

// Held between opening the create modal and a successful create: the chosen
// avatar has nowhere to live server-side until the Agent exists, so we keep the
// File and its preview URL client-side and upload once creation returns.
// =====================================================================
// External engines
// =====================================================================
// An Agent may run on an external engine: a program on this machine speaking
// ACP (Claude Code, Codex, ...). Its turns are answered there; the console
// picks the program, checks that it answers and installs it when missing.
let engineCatalog = null;
// Last check per Agent id ('' is the create form, 'sdk:codex' the CLI login).
const engineChecks = Object.create(null);
const ENGINE_CUSTOM = '__custom';
// The create form's own runtime, listed first in the same picker.
const ENGINE_BUILTIN = '__builtin';
const ENGINE_PERMISSIONS = ['read-only', 'workspace-write', 'full-access'];
const ENGINE_NAMES = { 'claude-code': 'Claude Code', codex: 'Codex', gemini: 'Gemini CLI', opencode: 'OpenCode' };
const ENGINE_ICONS = {
    [ENGINE_BUILTIN]: 'cowagent', 'claude-code': 'claudeAPI', codex: 'codex',
    gemini: 'gemini', opencode: 'opencode', [ENGINE_CUSTOM]: 'custom',
};
// Single-colour marks, inverted in dark mode to stay visible.
const ENGINE_ICONS_DARK_INVERT = new Set(['opencode', 'custom']);
// Variables each preset may read. Used when switching engines so the previous
// one's keys (and addresses) are dropped even if the catalog omits env_names.
const ENGINE_ENV_NAMES = {
    'claude-code': ['ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', 'ANTHROPIC_MODEL'],
    codex: ['OPENAI_API_KEY', 'OPENAI_BASE_URL', 'CODEX_API_KEY'],
    gemini: ['GEMINI_API_KEY', 'GOOGLE_GEMINI_BASE_URL'],
};

function engineApi(body) {
    return fetch('/api/agents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    }).then(r => r.json()).then(data => {
        if (data.status !== 'success') throw new Error(data.code === 'stale_roster' ? t('agents_stale') : (data.message || 'Request failed'));
        return data.result;
    });
}

function loadEngineCatalog(force) {
    if (engineCatalog && !force) return Promise.resolve(engineCatalog);
    return engineApi({ action: 'list_engines' }).then(result => { engineCatalog = result; return result; });
}

function engineLabel(engine) {
    if (!engine) return '';
    if (engine.preset) return ENGINE_NAMES[engine.preset] || engine.preset;
    return (engine.command || [])[0] || t('agents_engine_external');
}

function enginePermissionLabel(mode) {
    return t('perm_' + mode.replace(/-/g, '_'));
}

function engineDropdownHTML(id) {
    return `<div id="${id}" class="cfg-dropdown" tabindex="0">
            <div class="cfg-dropdown-selected">
                <span class="cfg-dropdown-text">--</span>
                <i class="fas fa-chevron-down cfg-dropdown-arrow"></i>
            </div>
            <div class="cfg-dropdown-menu"></div>
        </div>`;
}

// What an external engine needs below its picker: the command for a custom
// one, whether it answers, its variables, and the rarely changed settings.
function engineFormHTML(prefix, engine) {
    engine = engine || {};
    const command = (engine.command || []).concat(engine.args || []).join(' ');
    const mode = engine.permission_mode || 'workspace-write';
    const share = engine.share_assets === false ? 'off' : 'on';
    const seg = ENGINE_PERMISSIONS.map(m => `<button type="button" class="agent-seg-btn${m === mode ? ' active' : ''}"
            data-mode="${m}">${escapeHtml(enginePermissionLabel(m))}</button>`).join('');
    const shareSeg = ['on', 'off'].map(v => `<button type="button" class="agent-seg-btn${v === share ? ' active' : ''}"
            data-mode="${v}">${escapeHtml(t(`agents_engine_share_${v}`))}</button>`).join('');
    return `
        <div id="${prefix}-engine-command-field" class="agent-field${engine.preset || !engine.command ? ' hidden' : ''}">
            ${fieldLabelWithTip(t('agents_engine_command'), t('agents_engine_command_hint'))}
            <input id="${prefix}-engine-command" value="${escapeHtml(command)}"
                   placeholder="${escapeHtml(t('agents_engine_command_placeholder'))}" class="agent-input font-mono">
        </div>
        <div id="${prefix}-engine-status" class="agent-engine-status"></div>
        <button type="button" class="agent-engine-more" aria-expanded="false"
                aria-controls="${prefix}-engine-advanced" onclick="toggleEngineAdvanced('${prefix}')">
            <i class="fas fa-chevron-right"></i><span>${escapeHtml(t('agents_engine_advanced'))}</span>
        </button>
        <div id="${prefix}-engine-advanced" class="agent-engine-advanced hidden">
            <div class="agent-field">
                ${fieldLabelWithTip(t('agents_engine_env'), t('agents_engine_env_hint'))}
                <div id="${prefix}-engine-env" class="agent-env-list"></div>
                <div class="agent-engine-links">
                    <button type="button" class="agent-engine-link" onclick="addEngineEnvRow('${prefix}')">
                        <i class="fas fa-plus"></i><span>${escapeHtml(t('agents_engine_env_add'))}</span>
                    </button>
                    <button type="button" id="${prefix}-engine-env-link" class="agent-engine-link hidden" onclick="linkEngineEnv('${prefix}')">
                        <i class="fas fa-link"></i><span>${escapeHtml(t('agents_engine_env_link'))}</span>
                    </button>
                </div>
            </div>
            <div class="agent-field">
                <div id="${prefix}-engine-permission-label"></div>
                <div id="${prefix}-engine-permission" class="agent-seg" role="group" data-value="${mode}">${seg}</div>
            </div>
            <div class="agent-field${engine.own_memory ? ' hidden' : ''}">
                ${fieldLabelWithTip(t('agents_engine_share'), t('agents_engine_share_hint'))}
                <div id="${prefix}-engine-share" class="agent-seg" role="group" data-value="${share}">${shareSeg}</div>
            </div>
        </div>`;
}

function toggleEngineAdvanced(prefix) {
    const box = document.getElementById(`${prefix}-engine-advanced`);
    if (!box) return;
    const open = box.classList.toggle('hidden') === false;
    box.previousElementSibling?.classList.toggle('open', open);
    box.previousElementSibling?.setAttribute('aria-expanded', String(open));
}

// --- Environment variables: one row per KEY / value ---------------------
// A value written as ${NAME} is a reference resolved when the program starts
// (CowAgent's own settings, ~/.cow/.env or the environment); it shows as linked
// instead of as text, so a key taken from the settings never reaches the page.
const ENGINE_ENV_REF = /^\$\{[A-Za-z_][A-Za-z0-9_]*\}$/;
// The variables last linked from a preset, per form: dropped when another
// engine is picked, as long as the user has not edited them.
const _engineEnvAuto = {};

function enginePreset(id) {
    return ((engineCatalog && engineCatalog.presets) || []).find(p => p.id === id) || null;
}

function engineEnvRowHTML(key, value, keyHint) {
    const ref = ENGINE_ENV_REF.test(value || '');
    const valueCell = ref
        ? `<div class="agent-env-ref" data-ref="${escapeHtml(value)}"><i class="fas fa-link"></i><span>${escapeHtml(t('agents_engine_env_ref'))}</span></div>`
        : `<input class="agent-input font-mono agent-env-value" value="${escapeHtml(value || '')}"
                  placeholder="${escapeHtml(t('agents_engine_env_value'))}" spellcheck="false" autocomplete="off">`;
    return `<div class="agent-env-row">
            <input class="agent-input font-mono agent-env-key" value="${escapeHtml(key || '')}"
                   placeholder="${escapeHtml(keyHint || 'KEY')}" spellcheck="false" autocomplete="off">
            ${valueCell}
            <button type="button" class="agent-env-remove" aria-label="${escapeHtml(t('agents_engine_env_remove'))}"
                    onclick="removeEngineEnvRow(this)"><i class="fas fa-xmark"></i></button>
        </div>`;
}

function renderEngineEnv(prefix, env, keyHint) {
    const list = document.getElementById(`${prefix}-engine-env`);
    if (!list) return;
    const rows = Object.entries(env || {});
    list.innerHTML = rows.length
        ? rows.map(([k, v]) => engineEnvRowHTML(k, v)).join('')
        : engineEnvRowHTML('', '', keyHint);
}

function addEngineEnvRow(prefix) {
    const list = document.getElementById(`${prefix}-engine-env`);
    if (!list) return;
    list.insertAdjacentHTML('beforeend', engineEnvRowHTML('', ''));
    list.lastElementChild?.querySelector('.agent-env-key')?.focus();
}

function removeEngineEnvRow(button) {
    const row = button.closest('.agent-env-row');
    const list = row && row.parentElement;
    if (!row || !list) return;
    if (list.children.length > 1) row.remove();
    else list.innerHTML = engineEnvRowHTML('', '');
    list.dispatchEvent(new Event('input'));
}

function readEngineEnv(prefix) {
    const env = {};
    document.querySelectorAll(`#${prefix}-engine-env .agent-env-row`).forEach(row => {
        const key = (row.querySelector('.agent-env-key')?.value || '').trim();
        const ref = row.querySelector('.agent-env-ref');
        const value = ref ? ref.dataset.ref : (row.querySelector('.agent-env-value')?.value || '').trim();
        if (key) env[key] = value;
    });
    return env;
}

// Names a preset reads (API keys and addresses). Prefers the catalog list,
// then the static map, then whatever keys are present on the preset object.
function engineEnvNames(preset) {
    if (!preset) return [];
    if (preset.env_names && preset.env_names.length) return preset.env_names;
    if (ENGINE_ENV_NAMES[preset.id]) return ENGINE_ENV_NAMES[preset.id];
    return [...new Set([...(preset.env_keys || []), ...Object.keys(preset.config_env || {})])];
}

// When the engine changes, drop what only the previous one reads and link
// CowAgent's own settings for the new one. Removing a row leaves the program
// on its own sign-in.
function switchEngineEnv(prefix, fromId, toId) {
    const from = enginePreset(fromId);
    const to = enginePreset(toId);
    const stale = new Set(engineEnvNames(from).concat(ENGINE_ENV_NAMES[fromId] || []));
    const env = {};
    Object.entries(readEngineEnv(prefix)).forEach(([k, v]) => { if (!stale.has(k)) env[k] = v; });
    // Switching to the local Codex SDK should use its own login. Linking an
    // API key is an explicit action in the editor.
    if (prefix !== 'agent-edit' || toId !== 'codex') Object.assign(env, to?.config_env || {});
    renderEngineEnv(prefix, env, to && (to.env_keys || [])[0]);
}

function linkDefaultEngineEnv(prefix, presetId) {
    const preset = enginePreset(presetId);
    if (!preset || !Object.keys(preset.config_env || {}).length) return;
    if (Object.keys(readEngineEnv(prefix)).length) return;
    renderEngineEnv(prefix, Object.assign({}, preset.config_env), (preset.env_keys || [])[0]);
}

function showEngineEnvLink(prefix, presetId) {
    const preset = enginePreset(presetId);
    const link = document.getElementById(`${prefix}-engine-env-link`);
    if (link) {
        link.dataset.preset = presetId || '';
        link.classList.toggle('hidden', !Object.keys((preset && preset.config_env) || {}).length);
    }
}

function linkEngineEnv(prefix) {
    const link = document.getElementById(`${prefix}-engine-env-link`);
    const presetId = link && link.dataset.preset;
    const preset = enginePreset(presetId);
    const drop = new Set(engineEnvNames(preset).concat(ENGINE_ENV_NAMES[presetId] || []));
    const env = {};
    Object.entries(readEngineEnv(prefix)).forEach(([k, v]) => { if (!drop.has(k)) env[k] = v; });
    Object.assign(env, (preset && preset.config_env) || {});
    renderEngineEnv(prefix, env, preset && (preset.env_keys || [])[0]);
    document.getElementById(`${prefix}-engine-env`)?.dispatchEvent(new Event('input'));
}

function enginePresetOptions(catalog, withBuiltin) {
    const presets = catalog && catalog.presets
        ? catalog.presets.map(p => ({ value: p.id, label: p.name, hint: p.installed ? '' : t('agents_engine_not_installed_short') }))
        : Object.entries(ENGINE_NAMES).map(([value, label]) => ({ value, label }));
    return (withBuiltin ? [{ value: ENGINE_BUILTIN, label: t('agents_engine_builtin') }] : [])
        .concat(presets, [{ value: ENGINE_CUSTOM, label: t('agents_engine_custom') }])
        .map(opt => {
            const icon = ENGINE_ICONS[opt.value];
            return icon ? Object.assign(opt, { icon: `/assets/logos/${icon}.svg`, iconInvert: ENGINE_ICONS_DARK_INVERT.has(icon) }) : opt;
        });
}

// Fill the engine picker (``${prefix}-engine-preset``) and the settings drawn
// by engineFormHTML. ``key`` is the Agent id the checks are kept under ('' for
// an Agent not created yet); a new Agent (``isNew``) is offered CowAgent itself
// first, as is an existing one moving to it (``withBuiltin``).
function initEngineForm(prefix, engine, key, onChange, isNew, withBuiltin) {
    engine = engine || {};
    const presetEl = document.getElementById(`${prefix}-engine-preset`);
    if (!presetEl) return Promise.resolve();
    let selected = engine.preset || (engine.command ? ENGINE_CUSTOM : (isNew ? ENGINE_BUILTIN : 'claude-code'));
    function showPermissionLabel() {
        const label = document.getElementById(`${prefix}-engine-permission-label`);
        const key = selected === 'codex' ? 'agents_engine_delegated_permission' : 'agents_engine_permission';
        if (label) label.innerHTML = fieldLabelWithTip(t(key), t(key + '_hint'));
    }
    showPermissionLabel();
    const choose = value => {
        const previous = selected;
        selected = value;
        showPermissionLabel();
        document.getElementById(`${prefix}-engine-command-field`)?.classList.toggle('hidden', value !== ENGINE_CUSTOM);
        if (value !== previous) {
            delete engineChecks[key];
            switchEngineEnv(prefix, previous, value);
        }
        showEngineEnvLink(prefix, value);
        renderEngineStatus(prefix, key);
        if (onChange) onChange(value);
    };
    const fill = catalog => initDropdown(presetEl, enginePresetOptions(catalog, isNew || withBuiltin), selected, choose);
    fill(engineCatalog);
    ['permission', 'share'].forEach(name => {
        const seg = document.getElementById(`${prefix}-engine-${name}`);
        seg?.querySelectorAll('.agent-seg-btn').forEach(btn => btn.addEventListener('click', () => {
            seg.dataset.value = btn.dataset.mode;
            seg.querySelectorAll('.agent-seg-btn').forEach(b => b.classList.toggle('active', b === btn));
        }));
    });
    renderEngineEnv(prefix, engine.env, (enginePreset(selected)?.env_keys || [])[0]);
    const envList = document.getElementById(`${prefix}-engine-env`);
    if (envList) envList.oninput = () => {
        delete engineChecks[key];
        renderEngineStatus(prefix, key);
    };
    renderEngineStatus(prefix, key);
    // The "not installed" marks and the settings to link arrive with the catalog.
    return loadEngineCatalog().then(catalog => {
        fill(catalog);
        showEngineEnvLink(prefix, selected);
        // A new Agent, or one with no env yet, gets CowAgent's settings linked.
        if (!(prefix === 'agent-edit' && selected === 'codex') && !Object.keys(engine.env || {}).length) {
            linkDefaultEngineEnv(prefix, selected);
        }
        renderEngineStatus(prefix, key);
    }).catch(() => {});
}

// The engine a form describes, on top of ``base`` so settings the form does
// not show (timeouts, the agent's own mode, ...) survive an edit.
function readEngineForm(prefix, base) {
    const engine = Object.assign({}, base || {}, { protocol: 'acp' });
    const preset = getDropdownValue(document.getElementById(`${prefix}-engine-preset`));
    delete engine.preset;
    delete engine.command;
    delete engine.args;
    if (preset === ENGINE_CUSTOM) {
        engine.command = (document.getElementById(`${prefix}-engine-command`)?.value || '').trim();
    } else {
        engine.preset = preset || (base && base.preset) || 'claude-code';
    }
    const perm = document.getElementById(`${prefix}-engine-permission`)?.dataset.value;
    if (perm && perm !== 'workspace-write') engine.permission_mode = perm; else delete engine.permission_mode;
    if (document.getElementById(`${prefix}-engine-share`)?.dataset.value === 'off') engine.share_assets = false;
    else delete engine.share_assets;
    const env = readEngineEnv(prefix);
    if (Object.keys(env).length) engine.env = env; else delete engine.env;
    return engine;
}

// Agent and SDK views can share one running job. Poll it once, even if
// several roster refreshes arrive before the CLI answers.
const pendingEngineJobs = new Map();

function waitEngineJob(job) {
    if (!job || job.state === 'done') return Promise.resolve(job?.result);
    const id = job.id;
    if (!pendingEngineJobs.has(id)) {
        const poll = async () => {
            while (job.state !== 'done') {
                await new Promise(resolve => setTimeout(resolve, 1500));
                job = await engineApi({ action: 'engine_job', job_id: id });
            }
            return job.result;
        };
        pendingEngineJobs.set(id, poll().finally(() => pendingEngineJobs.delete(id)));
    }
    return pendingEngineJobs.get(id);
}

function restoreEngineChecks(jobs) {
    for (const [key, entry] of Object.entries(engineChecks)) {
        if (entry.jobId && !jobs[key]) delete engineChecks[key];
    }
    for (const [key, job] of Object.entries(jobs)) {
        // The server also lists the shared job under each saved Agent id.
        if (key !== SDK_CODEX_KEY && job.id === jobs[SDK_CODEX_KEY]?.id) continue;
        const prior = engineChecks[key];
        if (prior?.jobId === job.id || (prior && !prior.jobId && prior.state !== 'done')) continue;
        const entry = { jobId: job.id, state: job.state === 'done' ? 'done' : 'checking', result: job.result };
        engineChecks[key] = entry;
        if (key === SDK_CODEX_KEY) refreshEngineCheck(key);
        if (entry.state === 'done') continue;
        waitEngineJob(job).catch(err => ({ status: 'error', message: err.message })).then(result => {
            if (engineChecks[key] !== entry) return;
            Object.assign(entry, { state: 'done', result });
            refreshEngineCheck(key);
            renderAgentsGrid();
        });
    }
}

function engineLoginHint(result) {
    const keys = (result.env_keys || []).join(' / ');
    if (result.login && keys) {
        return t('agents_engine_login_hint').replace('{login}', result.login).replace('{keys}', keys);
    }
    if (result.login) return t('agents_engine_login_hint_cmd').replace('{login}', result.login);
    return result.message || '';
}

function engineLoginDocs() {
    const base = currentLang === 'zh' ? 'https://docs.cowagent.ai/zh' : 'https://docs.cowagent.ai';
    return `<a href="${base}/multi-agent/external#login" target="_blank" rel="noopener">${escapeHtml(t('agents_engine_login_docs'))}</a>`;
}

// The device code the user enters on the authorization page.
function engineSignInHtml(s) {
    if (!s.user_code) return '';
    const url = escapeHtml(s.verification_url || '');
    return t('agents_engine_sign_in_code')
        .replace('{url}', `<a href="${url}" target="_blank" rel="noopener">${url}</a>`)
        .replace('{code}', `<code class="agent-engine-code">${escapeHtml(s.user_code)}</code>`);
}

// Keep the SDK panel, Agent editor and roster indicators in sync.
function engineStatusDot(status) {
    switch (status) {
        case 'ready': return 'ok';
        case 'unverified': return 'unverified';
        case 'needs_login': return 'warn';
        case 'not_installed': return '';
        default: return 'bad';
    }
}

// Match probe._check_key: permissions and shared assets do not change the CLI login.
function engineCheckKey(agentId, engine, preset = engine?.preset, env = engine?.env) {
    if (preset !== 'codex' || engine?.mode || Object.keys(env || {}).length) return agentId;
    // Switching presets drops the previous command and arguments.
    if (engine?.preset === preset && (engine.command?.length || engine.args?.length)) return agentId;
    return SDK_CODEX_KEY;
}

function refreshEngineCheck(key) {
    if (key === SDK_CODEX_KEY) renderEngineStatus('sdk-codex', key);
    if (selectedAdminAgentId) renderEngineStatus('agent-edit', selectedAdminAgentId, key);
    renderEngineStatus('agent-create', '', key);
}

function renderEngineStatus(prefix, agentId, changedKey) {
    if (prefix === 'agent-edit' && selectedAdminAgentId !== agentId) return;
    const box = document.getElementById(`${prefix}-engine-status`);
    if (!box) return;
    const presetId = engineStatusPreset(prefix);
    const stored = prefix === 'agent-edit' ? findAgent(agentId)?.engine : null;
    // Unsaved choices and environment edits must take effect immediately.
    const key = prefix === 'sdk-codex' ? SDK_CODEX_KEY
        : engineCheckKey(agentId, stored, presetId, readEngineEnv(prefix));
    if (changedKey !== undefined && key !== changedKey) return;
    const actionPrefix = key === SDK_CODEX_KEY ? 'sdk-codex' : prefix;
    box.classList.remove('opacity-0');
    const button = (fn, label, icon, primary) =>
        `<button type="button" class="agent-btn ${primary ? 'agent-btn-primary' : 'agent-btn-ghost'} agent-btn-sm"
                 onclick="${fn}('${actionPrefix}','${escapeHtml(key)}')"><i class="fas ${icon} mr-1"></i>${escapeHtml(label)}</button>`;
    const checkBtn = button('checkEngine', t('agents_engine_check'), 'fa-stethoscope');
    let entry = engineChecks[key];
    // The catalog only checks PATH, so displaying installation options costs no model call.
    const preset = enginePreset(presetId);
    // App Server may run directly from Codex Desktop without codex-acp on PATH.
    const appServer = presetId === 'codex' && codexToolMode === 'cowagent';
    if (preset && !appServer && (!entry || entry.state === 'done')) {
        if (!preset.installed && !entry?.result?.title) {
            entry = { result: {
                status: 'not_installed', program: preset.command, npm: engineCatalog.npm,
                installable: engineCatalog.npm && !!preset.install, fallback: preset.fallback,
            } };
        } else if (entry?.result?.status === 'not_installed') {
            entry = null;
        }
    }
    let dot = '', text = t('agents_engine_status_unknown'), extra = '', extraHtml = '', actions = checkBtn;
    if (entry && entry.state === 'checking') {
        text = t('agents_engine_checking'); actions = '';
    } else if (entry && entry.state === 'installing') {
        text = t('agents_engine_installing'); actions = '';
    } else if (entry && entry.state === 'signing_in') {
        text = t('agents_engine_signing_in');
        extraHtml = entry.canceled ? '' : engineSignInHtml(entry.signIn || {});
        actions = button('cancelEngineSignIn', t('cancel'), 'fa-xmark');
    } else if (entry && entry.result) {
        const r = entry.result;
        dot = engineStatusDot(r.status);
        if (r.status === 'ready' || r.status === 'unverified') {
            const info = r.agent || {};
            const who = [info.title || info.name, info.version].filter(Boolean).join(' ');
            text = t('agents_engine_' + r.status) + (who ? ` · ${who}` : '');
        } else if (r.status === 'not_installed') {
            text = t('agents_engine_not_installed').replace('{program}', r.program || '');
            if (r.installable) actions = button('installEngine', t('agents_engine_install'), 'fa-download', true) + checkBtn;
            else extra = r.npm ? t('agents_engine_not_on_path') : t('agents_engine_need_npm');
            if (r.fallback) extra = t('agents_engine_fallback');
        } else if (r.status === 'needs_login') {
            text = t('agents_engine_needs_login');
        } else {
            text = r.title || t('agents_engine_error');
            if (!r.login) extra = r.message || '';
        }
        // Not signed in, or its credentials were refused: say how to sign in.
        if (r.login) {
            const why = r.status === 'needs_login' ? '' : `${escapeHtml(r.message || '')}\n`;
            extraHtml = `${why}${escapeHtml(engineLoginHint(r))} ${engineLoginDocs()}`;
            if (r.sign_in === 'chatgpt') {
                actions = button('signInEngine', t('agents_engine_sign_in'), 'fa-right-to-bracket', true) + checkBtn;
            }
        }
    }
    const busy = entry && ['checking', 'installing', 'signing_in'].includes(entry.state);
    const mark = busy
        ? '<i class="fas fa-circle-notch fa-spin agent-engine-spin"></i>'
        : `<span class="agent-engine-dot ${dot}"></span>`;
    if (extra) extraHtml = escapeHtml(extra);
    box.innerHTML = `<div class="agent-engine-status-row">${mark}
            <span class="agent-engine-status-text">${escapeHtml(text)}</span>
            <span class="agent-engine-actions">${actions}</span>
        </div>${extraHtml ? `<div class="agent-engine-status-extra">${extraHtml}</div>` : ''}`;
}

let _engineCheckSeq = 0;

function _engineCheckDone(key, result, seq) {
    // A check for settings since changed (another engine picked) is dropped.
    if (seq && (engineChecks[key] || {}).seq !== seq) return;
    engineChecks[key] = { state: 'done', result };
    refreshEngineCheck(key);
    // Installation and sign-in can change the account behind the SDK card.
    if (key === SDK_CODEX_KEY && result === null) refreshSdkUsage(true);
    renderAgentsGrid();
}

// The SDK page checks a fixed preset with its own CLI login. The Agent
// editor checks the form, including its unsaved environment overrides.
function engineStatusPreset(prefix) {
    const picker = document.getElementById(`${prefix}-engine-preset`);
    return picker ? getDropdownValue(picker) : document.getElementById(`${prefix}-engine-status`)?.dataset.preset;
}

function checkEngine(prefix, key) {
    const preset = document.getElementById(`${prefix}-engine-status`)?.dataset.preset;
    const agent = key ? findAgent(key) : null;
    const engine = preset ? { protocol: 'acp', preset } : readEngineForm(prefix, agent && agent.engine);
    if (engine.command === '') {
        _engineCheckDone(key, { status: 'error', message: t('agents_engine_command_required') });
        return;
    }
    const seq = ++_engineCheckSeq;
    engineChecks[key] = { state: 'checking', seq };
    refreshEngineCheck(key);
    const body = { action: 'check_engine', engine };
    if (key && !preset) body.id = key;
    engineApi(body)
        .then(waitEngineJob)
        .then(result => _engineCheckDone(key, result || { status: 'error' }, seq))
        .catch(err => _engineCheckDone(key, { status: 'error', message: err.message }, seq));
}

function installEngine(prefix, key) {
    const preset = engineStatusPreset(prefix);
    engineChecks[key] = { state: 'installing' };
    refreshEngineCheck(key);
    engineApi({ action: 'install_engine', preset })
        .then(waitEngineJob)
        .then(result => {
            if (result && result.status === 'installed') {
                return loadEngineCatalog(true).then(() => _engineCheckDone(key, null));
            }
            const r = result || {};
            _engineCheckDone(key, {
                status: 'error',
                title: t('agents_engine_install_failed'),
                message: [r.message, r.output].filter(Boolean).join('\n'),
            });
        })
        .catch(err => _engineCheckDone(key, {
            status: 'error', title: t('agents_engine_install_failed'), message: err.message,
        }));
}

let _engineSignInTimer = null;

// Device authorization does not send a connectivity prompt.
function signInEngine(prefix, key) {
    const preset = engineStatusPreset(prefix);
    const result = (engineChecks[key] || {}).result;
    engineChecks[key] = { state: 'signing_in', preset, result };
    refreshEngineCheck(key);
    _engineSignInStep(prefix, key, 'login');
}

function _engineSignInStep(prefix, key, op) {
    clearTimeout(_engineSignInTimer);
    const entry = engineChecks[key];
    if (!entry || entry.state !== 'signing_in') return;
    const failed = message => _engineCheckDone(key, {
        status: 'error', title: t('agents_engine_sign_in_failed'), message,
    });
    const cancel = () => engineApi({ action: 'engine_sign_in', preset: entry.preset, op: 'cancel' });
    engineApi({ action: 'engine_sign_in', preset: entry.preset, op }).then(s => {
        // The form closed or another engine was picked: drop the pending code.
        const closed = !document.getElementById(`${prefix}-engine-status`);
        if (engineChecks[key] !== entry || closed) {
            if (closed && engineChecks[key] === entry) delete engineChecks[key];
            if ((engineChecks[key] || {}).state !== 'signing_in') cancel().catch(() => {});
            return;
        }
        // A cancel sent before the code arrived had nothing to stop yet.
        if (entry.canceled && s.phase === 'waiting') cancel().catch(() => {});
        if (s.phase === 'error') return failed(s.message || '');
        if (s.phase === 'idle') {
            if (s.signed_in) _engineCheckDone(key, null);
            else _engineCheckDone(key, entry.result || { status: 'needs_login' });
            return;
        }
        entry.signIn = s;
        refreshEngineCheck(key);
        _engineSignInTimer = setTimeout(() => _engineSignInStep(prefix, key, 'status'), 1500);
    }).catch(err => failed(err.message));
}

function cancelEngineSignIn(prefix, key) {
    const entry = engineChecks[key];
    if (!entry || entry.state !== 'signing_in') return;
    entry.canceled = true;
    engineApi({ action: 'engine_sign_in', preset: entry.preset, op: 'cancel' })
        .then(() => _engineSignInStep(prefix, key, 'status'))
        .catch(() => {});
}

// The status dot a roster card shows for an Agent checked in this page view.
function engineCardDot(agent) {
    const entry = engineChecks[engineCheckKey(agent.id, agent.engine)];
    if (!entry?.result?.status) return '';
    const status = entry.result.status;
    const label = status === 'not_installed' ? 'not_installed_short' : status;
    return `<span class="agent-engine-dot ${engineStatusDot(status)}" title="${escapeHtml(t('agents_engine_' + label))}"></span>`;
}

let _pendingCreateAvatar = null;
// Which roster group the create form was opened from: 'agent' or 'avatar'.
let _createKind = 'agent';
// The name the form filled in from the chosen preset, replaced again on the
// next pick as long as the user has not typed over it.
let _createAutoName = '';

// What the Agent being filled in would look like: no id yet, so the disc is the
// neutral tone and only the initial follows the name.
function createAvatarDraft() {
    const name = document.getElementById('agent-create-name');
    return { id: '', name: (name && name.value) || '', avatar: '' };
}

// Repaint just the preview disc as the name is typed. The whole picker is not
// re-rendered because that would rebind the upload input on every keystroke.
function refreshCreateAvatarPreview() {
    if (_pendingCreateAvatar) return;
    const slot = document.querySelector('#agent-create-avatar .agent-avatar-picker-preview');
    if (slot) slot.innerHTML = agentAvatarHTML(createAvatarDraft(), 56);
}

// The create modal's avatar picker: same look as the edit one, but the upload
// is staged locally (preview from an object URL) instead of POSTed immediately.
function renderCreateAvatarPicker() {
    const box = document.getElementById('agent-create-avatar');
    if (!box) return;
    const preview = _pendingCreateAvatar
        ? `<img class="agent-avatar agent-avatar-56" src="${_pendingCreateAvatar.url}" alt="">`
        : agentAvatarHTML(createAvatarDraft(), 56);
    box.innerHTML = `
        <div class="agent-avatar-picker-preview">${preview}</div>
        <div class="agent-avatar-picker-body">
            <button type="button" class="agent-avatar-upload">
                <i class="fas fa-arrow-up-from-bracket"></i><span>${escapeHtml(t('agents_avatar_upload'))}</span>
                <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden>
            </button>
        </div>`;
    const upload = box.querySelector('.agent-avatar-upload');
    const input = upload.querySelector('input');
    upload.addEventListener('click', () => input.click());
    input.addEventListener('change', () => {
        const file = input.files && input.files[0];
        if (!file) return;
        if (_pendingCreateAvatar && _pendingCreateAvatar.url) URL.revokeObjectURL(_pendingCreateAvatar.url);
        _pendingCreateAvatar = { file, url: URL.createObjectURL(file) };
        renderCreateAvatarPicker();
    });
}

function openAgentCreateForm(kind) {
    const form = document.getElementById('agent-create-form');
    if (!form) return;
    _createKind = kind === 'avatar' ? 'avatar' : 'agent';
    const isAvatar = _createKind === 'avatar';
    form.classList.remove('hidden');
    const name = document.getElementById('agent-create-name');
    // The id is typed by hand or left blank on purpose; nothing writes to it
    // while the form is open. A blank one is filled in once, at submit.
    const id = document.getElementById('agent-create-id');
    const description = document.getElementById('agent-create-description');
    [name, id, description].forEach(el => { if (el) el.value = ''; });
    const titleKey = isAvatar ? 'agents_create_avatar' : 'agents_create';
    const title = document.getElementById('agent-create-title');
    if (title) { title.dataset.i18n = titleKey; title.textContent = t(titleKey); }
    const submit = document.getElementById('agent-create-submit');
    if (submit) { submit.dataset.i18n = titleKey; submit.textContent = t(titleKey); }
    if (name) {
        const key = isAvatar ? 'agents_avatar_name_placeholder' : 'agents_name_placeholder';
        name.dataset.i18nPlaceholder = key;
        name.placeholder = t(key);
    }
    if (description) {
        const key = isAvatar ? 'agents_avatar_description_placeholder' : 'agents_description_placeholder';
        description.dataset.i18nPlaceholder = key;
        description.placeholder = t(key);
    }
    const cloneLabel = document.getElementById('agent-create-clone-label');
    if (cloneLabel) {
        const key = isAvatar ? 'agents_clone_label_avatar' : 'agents_clone_label';
        cloneLabel.dataset.i18n = key;
        cloneLabel.textContent = t(key);
    }
    setAgentCreateStatus('');
    const createSubmit = document.getElementById('agent-create-submit');
    if (createSubmit) createSubmit.disabled = false;

    // The Agent has no home to store an avatar in yet, so the upload is held in
    // memory and previewed locally; it is POSTed the moment creation succeeds.
    _pendingCreateAvatar = null;
    renderCreateAvatarPicker();
    if (name && !name.dataset.avatarBound) {
        name.dataset.avatarBound = '1';
        // Without an upload the face is the name's first character, so the
        // preview has to follow what is being typed.
        name.addEventListener('input', refreshCreateAvatarPreview);
    }

    const clone = document.getElementById('agent-create-clone');
    if (clone) {
        // Options carry the agent so both the row and the trigger show its
        // avatar + name; "blank" (no clone) has no face.
        const opts = [{ value: '', label: t('agents_clone_none') }].concat(
            enabledAgents().filter(a => !a.engine && agentKind(a) === _createKind
                && agentBelongsToCurrentUser(a)).map(a => ({
                value: a.id,
                label: a.name || a.id,
                agent: a,
            }))
        );
        initDropdown(clone, opts, '', () => {});
    }

    const settings = document.getElementById('agent-create-engine');
    if (settings) settings.innerHTML = engineFormHTML('agent-create', null);
    delete engineChecks[''];
    _createAutoName = '';
    initEngineForm('agent-create', null, '', onCreateEngineChange, true);
    onCreateEngineChange(ENGINE_BUILTIN);
}

function createEngineChoice() {
    return getDropdownValue(document.getElementById('agent-create-engine-preset')) || ENGINE_BUILTIN;
}

// CowAgent keeps its clone and knowledge options; an external engine swaps
// them for its own settings.
function onCreateEngineChange(value) {
    const builtin = value === ENGINE_BUILTIN;
    document.querySelectorAll('#agent-create-form [data-builtin-only]')
        .forEach(el => el.classList.toggle('hidden', !builtin));
    document.getElementById('agent-create-engine')?.classList.toggle('hidden', builtin);
    if (_createKind !== 'avatar') fillCreateNameFromPreset(value);
}

function fillCreateNameFromPreset(preset) {
    const name = document.getElementById('agent-create-name');
    if (!name) return;
    const current = name.value.trim();
    if (current && current !== _createAutoName) return;
    _createAutoName = ENGINE_NAMES[preset] || '';
    name.value = _createAutoName;
    refreshCreateAvatarPreview();
}

function closeAgentCreateForm() {
    document.getElementById('agent-create-form')?.classList.add('hidden');
    if (_pendingCreateAvatar && _pendingCreateAvatar.url) URL.revokeObjectURL(_pendingCreateAvatar.url);
    _pendingCreateAvatar = null;
}

document.addEventListener('click', (e) => {
    const menu = document.getElementById('composer-agent-menu');
    const btn = document.getElementById('composer-agent-btn');
    if (menu && !menu.classList.contains('hidden') && !menu.contains(e.target) && btn && !btn.contains(e.target)) {
        menu.classList.add('hidden');
    }
    const modal = document.getElementById('agent-create-form');
    if (modal && !modal.classList.contains('hidden') && e.target === modal) {
        closeAgentCreateForm();
    }
    const teamModal = document.getElementById('team-chat-modal');
    if (teamModal && !teamModal.classList.contains('hidden') && e.target === teamModal) {
        closeTeamChatModal();
    }
});

// 切换模拟用户后刷新管理页：重新拉取部门清单，重建“我的部门”人员列表，
// 关闭已不在清单里的详情，并把不可用的对话智能体（如他人的分身）回退到默认。
function refreshAgentViewForCurrentUser() {
    const apply = () => {
        const visible = visibleAgentCatalog();
        const profileGone = selectedUserProfileId
            && !departmentPeople().some(person => person.user.id === selectedUserProfileId);
        if ((selectedAdminAgentId && !visible.some(a => a.id === selectedAdminAgentId)) || profileGone) {
            closeAgentDetail();
        } else {
            renderAgentsGrid();
            if (selectedAdminAgentId) renderAgentDetail();
        }
        const active = findAgent(activeAgentId);
        if (!active || !canUseAgent(active)) {
            activeAgentId = defaultAgentId;
            localStorage.setItem('cow_active_agent', activeAgentId);
        }
        renderComposerIdentity();
        if (typeof refreshComposerAgentMenuIfOpen === 'function') refreshComposerAgentMenuIfOpen();
        syncMemoryAgentSelection();
        renderMemoryAgentSelect();
    };
    const ready = typeof ensureDepartmentCatalog === 'function'
        ? Promise.resolve(ensureDepartmentCatalog(true)).catch(() => {})
        : Promise.resolve();
    return ready.then(apply);
}

// 创建弹窗的状态提示与其它 `*-status` 元素一样受全局 opacity-0 约定影响
// （见 navigateTo / setLanguage 的批量淡出），有文案时必须显式移除 opacity-0，
// 否则校验失败或服务端错误会被永久隐藏，看起来就像点击“没有反应”。
function setAgentCreateStatus(text) {
    const status = document.getElementById('agent-create-status');
    if (!status) return;
    status.textContent = text || '';
    status.classList.toggle('opacity-0', !text);
}

function createAgentWorkspace(_retried) {
    const name = document.getElementById('agent-create-name').value.trim();
    if (!name) {
        setAgentCreateStatus(t('agents_name_required'));
        return;
    }
    // A hand-typed id is used as given; blank falls back to the name's slug,
    // and then to a random one when the name has no ascii to slug (e.g. it is
    // written in Chinese). Generated here rather than while typing so the field
    // stays exactly as the user left it.
    const typed = document.getElementById('agent-create-id').value.trim();
    const id = typed || freeAgentId(slugAgentId(name)) || randomAgentId();
    // Mirrors the server's rule, so a bad id is caught before the round trip.
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(id)) {
        setAgentCreateStatus(t('agents_id_invalid'));
        return;
    }
    const body = {
        action: 'create',
        id,
        name,
        description: document.getElementById('agent-create-description')?.value.trim() || '',
        kind: _createKind,
        revision: rosterRevision,
        user_id: typeof currentUserId === 'function' ? currentUserId() : undefined,
    };
    const engineChoice = createEngineChoice();
    if (engineChoice !== ENGINE_BUILTIN) {
        body.engine = readEngineForm('agent-create');
        if (body.engine.command === '') {
            setAgentCreateStatus(t('agents_engine_command_required'));
            return;
        }
    } else {
        body.clone_from = getDropdownValue(document.getElementById('agent-create-clone')) || null;
    }
    const submit = document.getElementById('agent-create-submit');
    if (submit) submit.disabled = true;
    setAgentCreateStatus('');
    fetch('/api/agents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    }).then(r => r.json()).then(data => {
        if (data.status !== 'success') {
            // 列表在别处已更新（另一个标签页、后台补齐默认智能体等）时 revision 会过期：
            // 创建本身不依赖旧列表，刷新到最新 revision 后自动重试一次。
            if (data.code === 'stale_roster' && !_retried) {
                return loadAgentCatalog().then(() => createAgentWorkspace(true));
            }
            throw new Error(data.code === 'stale_roster' ? t('agents_stale') : (data.message || 'Create failed'));
        }
        if (data.revision) rosterRevision = data.revision;
        // Now that the workspace exists, push the staged avatar (if any) before
        // reloading, so the roster arrives already carrying the new image.
        const avatarStep = _pendingCreateAvatar
            ? uploadAgentAvatar(id, _pendingCreateAvatar.file).catch(() => {})
            : Promise.resolve();
        closeAgentCreateForm();
        return avatarStep.then(() => loadAgentCatalog()).then(() => openAgentDetail(id));
    }).then(() => {
        if (submit) submit.disabled = false;
    }).catch(err => {
        setAgentCreateStatus(err.message || 'Create failed');
        if (submit) submit.disabled = false;
    });
}

// An Agent on an external engine moving to CowAgent drops the engine settings.
function onEditEngineChange(value) {
    const builtin = value === ENGINE_BUILTIN;
    document.getElementById('agent-edit-engine-settings')?.classList.toggle('hidden', builtin);
    document.getElementById('agent-edit-api')?.classList.toggle('hidden', !builtin);
    document.getElementById('agent-edit-builtin-hint')?.classList.toggle('hidden',
        !builtin || !findAgent(selectedAdminAgentId)?.engine);
}

function saveAgentProfile(confirmed) {
    const agent = findAgent(selectedAdminAgentId);
    if (!agent || !canModifyAgent(agent)) return;
    const payload = {
        name: document.getElementById('agent-edit-name')?.value.trim(),
        description: document.getElementById('agent-edit-description')?.value.trim() || '',
    };
    const choice = getDropdownValue(document.getElementById('agent-edit-engine-preset'));
    const toBuiltin = agent.engine && choice === ENGINE_BUILTIN;
    if (toBuiltin) {
        if (confirmed !== true) {
            showConfirmDialog({
                title: t('agents_engine_to_builtin_title'),
                message: t('agents_engine_to_builtin_confirm').replace('{name}', agent.name || agent.id),
                okText: t('agents_engine_to_builtin_ok'),
                cancelText: t('cancel'),
                onConfirm: () => saveAgentProfile(true),
            });
            return;
        }
        payload.engine = null;
    } else if (choice && choice !== ENGINE_BUILTIN) {
        payload.engine = readEngineForm('agent-edit', agent.engine);
        if (payload.engine.command === '') {
            const status = document.getElementById('agent-profile-status');
            if (status) status.textContent = t('agents_engine_command_required');
            return;
        }
    }
    // Absent for the default Agent, which follows the configured model.
    const picker = document.getElementById('agent-edit-model');
    if (picker && choice === ENGINE_BUILTIN) {
        const [provider, model] = (getDropdownValue(picker) || '').split('|');
        payload.model = model || '';
        payload.bot_type = provider || '';
    }
    // The write itself is quick; the follow-up catalog reload is what's slow
    // (the default Agent carries a large skill list). Confirm optimistically so
    // the feedback is instant, and only override it if the save actually fails.
    flashAgentProfileStatus();
    updateAgentWorkspace(agent.id, payload).then(ok => {
        if (ok && agent.id === activeAgentId) refreshSessionSettings();
        if (!ok) {
            _agentSavedFlashUntil = 0;
            const status = document.getElementById('agent-profile-status');
            if (status) {
                status.textContent = t('agents_save_failed');
                status.classList.remove('agent-status-ok');
            }
        }
    });
}

/* A brief inline confirmation on the detail pane's status line. A save reloads
   the catalog and can re-render this pane more than once (the model catalog
   arrives async), so the confirmation is kept as a deadline that every render
   re-applies, rather than a one-shot write a later render would wipe. */
let _agentSavedFlashUntil = 0;

function paintAgentSavedFlash() {
    const status = document.getElementById('agent-profile-status');
    if (!status) return;
    if (Date.now() < _agentSavedFlashUntil) {
        status.textContent = t('agents_saved');
        status.classList.add('agent-status-ok');
    }
}

function flashAgentProfileStatus() {
    _agentSavedFlashUntil = Date.now() + 2200;
    paintAgentSavedFlash();
    clearTimeout(flashAgentProfileStatus._t);
    flashAgentProfileStatus._t = setTimeout(() => {
        _agentSavedFlashUntil = 0;
        const status = document.getElementById('agent-profile-status');
        if (!status) return;
        status.textContent = '';
        status.classList.remove('agent-status-ok');
    }, 2200);
}

function uploadAgentAvatar(agentId, file) {
    if (!file) return;
    const target = findAgent(agentId);
    if (target && !canModifyAgent(target)) return;
    const picker = document.getElementById('agent-edit-avatar');
    if (picker) picker.classList.add('is-uploading');
    const status = document.getElementById('agent-profile-status');
    if (status) { status.classList.remove('agent-status-ok'); status.textContent = ''; }
    const form = new FormData();
    form.append('avatar', file);
    if (typeof currentUserId === 'function') form.append('user_id', currentUserId());
    return fetch(`/api/agents/${encodeURIComponent(agentId)}/avatar`, { method: 'POST', body: form })
        .then(r => r.json())
        .then(data => {
            if (data.status !== 'success') throw new Error(data.message || 'Upload failed');
            // The image already persisted server-side. Patch the local catalog in
            // place and repaint just the affected surfaces, rather than reloading
            // the whole roster (slow when the default Agent carries many skills).
            avatarVersions[agentId] = String(Date.now());
            if (data.revision) rosterRevision = data.revision;
            const agent = findAgent(agentId);
            if (agent) agent.avatar = 'image';
            renderAgentsGrid();
            if (selectedAdminAgentId === agentId) renderAgentDetail();
            renderComposerIdentity();
            refreshBubbleAvatars();
            flashAgentProfileStatus();
        })
        .catch(err => {
            const s = document.getElementById('agent-profile-status');
            if (s) { s.classList.remove('agent-status-ok'); s.textContent = err.message; }
        })
        .then(() => {
            const p = document.getElementById('agent-edit-avatar');
            if (p) p.classList.remove('is-uploading');
        });
}

function updateAgentWorkspace(agentId, updates, _retried) {
    return fetch('/api/agents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            action: 'update',
            id: agentId,
            revision: rosterRevision,
            user_id: typeof currentUserId === 'function' ? currentUserId() : undefined,
            ...updates,
        }),
    }).then(r => r.json()).then(data => {
        if (data.status !== 'success') {
            // Two quick edits race: the second still carried the revision from
            // before the first landed. Re-sync and retry once, silently, so a
            // fast click just works instead of showing a lock error.
            if (data.code === 'stale_roster' && !_retried) {
                return loadAgentCatalog().then(() => updateAgentWorkspace(agentId, updates, true));
            }
            throw new Error(data.code === 'stale_roster' ? t('agents_stale') : (data.message || 'Update failed'));
        }
        return loadAgentCatalog().then(() => true);
    }).catch(err => {
        const status = document.getElementById('agent-profile-status') || document.getElementById('agent-editor-status');
        if (status) status.textContent = err.message;
        return false;
    });
}

// 把智能体复制一份到自己名下（ID 由后端生成为 原ID-自己ID，默认智能体与分身不可复制）。
function copyAgentToMine(agentId, _retried) {
    const source = findAgent(agentId);
    if (!source || !canCopyAgent(source)) return;
    const status = document.getElementById('agent-profile-status');
    if (status) {
        status.classList.remove('agent-status-ok');
        status.textContent = t('agents_copying');
    }
    fetch('/api/agents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            action: 'copy',
            id: agentId,
            revision: rosterRevision,
            user_id: typeof currentUserId === 'function' ? currentUserId() : undefined,
        }),
    }).then(r => r.json()).then(data => {
        if (data.status !== 'success') {
            if (data.code === 'stale_roster' && !_retried) {
                return loadAgentCatalog().then(() => copyAgentToMine(agentId, true));
            }
            const raw = data.message || '';
            if (/already copied|already exists/i.test(raw)) {
                throw new Error(t('agents_copy_exists'));
            }
            throw new Error(data.code === 'stale_roster' ? t('agents_stale') : (raw || t('agents_copy_failed')));
        }
        if (data.revision) rosterRevision = data.revision;
        const newId = data.result && data.result.id;
        return loadAgentCatalog().then(() => { if (newId) openAgentDetail(newId); });
    }).catch(err => {
        const el = document.getElementById('agent-profile-status');
        if (el) el.textContent = err.message || t('agents_copy_failed');
    });
}

function deleteAgent(agentId) {
    const agent = findAgent(agentId);
    if (!agent || !canModifyAgent(agent)) return;
    if (agentIsDefaultForOwner(agent)) return; // 默认智能体不可删除
    const isAvatar = agentKind(agent) === 'avatar';
    showConfirmDialog({
        title: t(isAvatar ? 'agents_avatar_delete_title' : 'agents_delete_title'),
        message: t(isAvatar ? 'agents_avatar_delete_confirm' : 'agents_delete_confirm').replace('{name}', agent.name || agentId),
        okText: t('agents_delete'),
        cancelText: t('cancel'),
        onConfirm: () => _performAgentDelete(agentId),
    });
}

function _performAgentDelete(agentId, _retried) {
    return fetch('/api/agents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            action: 'delete',
            id: agentId,
            revision: rosterRevision,
            user_id: typeof currentUserId === 'function' ? currentUserId() : undefined,
        }),
    }).then(r => r.json()).then(data => {
        if (data.status !== 'success') {
            if (data.code === 'stale_roster' && !_retried) {
                return loadAgentCatalog().then(() => _performAgentDelete(agentId, true));
            }
            throw new Error(data.code === 'stale_roster' ? t('agents_stale') : (data.message || 'Delete failed'));
        }
        // Leaving the detail open on a now-deleted Agent would show a ghost.
        if (selectedAdminAgentId === agentId) closeAgentDetail();
        // A conversation owned by the deleted Agent falls back to the default.
        if (activeAgentId === agentId) {
            activeAgentId = defaultAgentId;
            localStorage.setItem('cow_active_agent', activeAgentId);
        }
        // Drop the deleted Agent's remembered session id — its conversations
        // went with the workspace, so the pinned id would only re-pin a ghost.
        localStorage.removeItem(`${SESSION_ID_KEY}:${agentId}`);
        return loadAgentCatalog().then(() => {
            renderComposerIdentity();
            // The Agent's sessions were removed server-side; refresh the open
            // list so its rows don't linger until the next unrelated reload.
            if (typeof loadSessionList === 'function') loadSessionList();
            return true;
        });
    }).catch(err => {
        const status = document.getElementById('agent-profile-status');
        if (status) status.textContent = err.message;
        else alert(err.message);
        return false;
    });
}

// The core files an Agent can be edited through. BOOTSTRAP.md exists on disk
// for internal use but isn't meant for hand-editing, so it's left out of the
// picker entirely. USER.md 按用户存放在 users/<user_id>/，不再是智能体核心文件。
// Each option carries a short hint (rendered on the right of the dropdown row)
// so the raw filename isn't the only clue to what it holds.
function defaultAgentCoreFile() {
    const agent = findAgent(selectedAdminAgentId);
    return agentKind(agent) === 'avatar' ? 'AVATAR.md' : 'AGENT.md';
}

function _agentCoreFileOptions() {
    const agent = findAgent(selectedAdminAgentId);
    const isAvatar = agentKind(agent) === 'avatar';
    return [
        isAvatar
            ? { value: 'AVATAR.md', label: 'AVATAR.md', hint: t('agents_core_file_avatar') }
            : { value: 'AGENT.md', label: 'AGENT.md', hint: t('agents_core_file_agent') },
        { value: 'RULE.md', label: 'RULE.md', hint: t('agents_core_file_rule') },
        { value: 'MEMORY.md', label: 'MEMORY.md', hint: t('agents_core_file_memory') },
    ];
}

let agentCoreViewMode = 'edit';

function initAgentCoreFileDropdown() {
    const el = document.getElementById('agent-core-file');
    if (!el) return;
    const options = _agentCoreFileOptions();
    const fallback = defaultAgentCoreFile();
    const current = options.some(o => o.value === el._ddValue) ? el._ddValue : fallback;
    initDropdown(el, options, current, () => loadAgentCoreFile());
}

function currentAgentCoreFile() {
    const el = document.getElementById('agent-core-file');
    return (el && el._ddValue) || defaultAgentCoreFile();
}

function setAgentCoreViewMode(mode) {
    agentCoreViewMode = mode;
    document.querySelectorAll('#agent-core-mode .agent-seg-btn').forEach(b => {
        b.classList.toggle('active', b.dataset.mode === mode);
    });
    const editor = document.getElementById('agent-core-editor');
    const preview = document.getElementById('agent-core-preview');
    if (!editor || !preview) return;
    if (mode === 'preview') {
        preview.innerHTML = renderMarkdown(editor.value || '');
        // Same post-processing chat messages get: syntax highlighting plus the
        // language label + copy button on each code block (renderMarkdown only
        // produces the raw <pre>; the headers are added to the live DOM after).
        if (typeof applyHighlighting === 'function') applyHighlighting(preview);
        editor.classList.add('hidden');
        preview.classList.remove('hidden');
    } else {
        preview.classList.add('hidden');
        editor.classList.remove('hidden');
    }
}

function loadAgentCoreFile() {
    if (!selectedAdminAgentId) return;
    initAgentCoreFileDropdown();
    const filename = currentAgentCoreFile();
    if (!filename) return;
    _paintCoreFileStatus('pending', '…');
    fetch(`/api/agents/${encodeURIComponent(selectedAdminAgentId)}/files/${encodeURIComponent(filename)}`)
        .then(r => r.json()).then(data => {
            if (data.status !== 'success') throw new Error(data.message || t('agents_save_failed'));
            selectedCoreRevision = data.revision;
            document.getElementById('agent-core-editor').value = data.content || '';
            document.getElementById('agent-editor-label').textContent = `${selectedAdminAgentId} / ${filename}`;
            // The revision hash meant nothing to a human reader; a blank status
            // (nothing to report) reads better than a stray hex fragment.
            const initial = !data.exists && findAgent(selectedAdminAgentId)?.engine;
            _paintCoreFileStatus('pending', initial ? t('sdk_initial_file') : '');
            // Refresh the preview in place if that's the active view, so
            // switching files while in preview mode doesn't show stale content.
            if (agentCoreViewMode === 'preview') setAgentCoreViewMode('preview');
        }).catch(err => { _paintCoreFileStatus('error', err.message); });
}

// Paint the save status with a colour + icon, not just bare text, so success
// and failure actually read differently at a glance. Success fades back to
// blank after a bit; failure stays until the next attempt so it isn't missed.
//
// Every other `*-status` element in this console is hidden via the shared
// `opacity-0` convention (see navigateTo/setLanguage, which blanket-fade any
// `[id$="-status"]` element on navigation). This one has the same id suffix
// so it gets caught by that same sweep — it must toggle `opacity-0` itself
// too, or a stray earlier sweep leaves it permanently invisible no matter
// what innerHTML is painted into it afterwards.
function _paintEditorStatus(statusId, kind, text) {
    const status = document.getElementById(statusId);
    if (!status) return;
    clearTimeout(status._paintTimer);
    status.classList.remove('agent-status-ok', 'agent-status-error');
    if (kind === 'ok') {
        status.innerHTML = `<i class="fas fa-check mr-1"></i>${escapeHtml(text)}`;
        status.classList.add('agent-status-ok');
        status.classList.remove('opacity-0');
        status._paintTimer = setTimeout(() => {
            status.textContent = '';
            status.classList.remove('agent-status-ok');
            status.classList.add('opacity-0');
        }, 2200);
    } else if (kind === 'error') {
        status.innerHTML = `<i class="fas fa-triangle-exclamation mr-1"></i>${escapeHtml(text)}`;
        status.classList.add('agent-status-error');
        status.classList.remove('opacity-0');
    } else {
        status.textContent = text || '';
        if (text) status.classList.remove('opacity-0');
    }
}

function _paintCoreFileStatus(kind, text) {
    _paintEditorStatus('agent-editor-status', kind, text);
}

function _paintUserProfileStatus(kind, text) {
    _paintEditorStatus('user-profile-status', kind, text);
}

function saveAgentCoreFile() {
    if (!selectedAdminAgentId) return;
    const agent = findAgent(selectedAdminAgentId);
    if (!agent || !canModifyAgent(agent)) return;
    const filename = currentAgentCoreFile();
    const btn = document.querySelector('#agent-detail-files button[onclick="saveAgentCoreFile()"]');
    _paintCoreFileStatus('pending', '…');
    if (btn) btn.disabled = true;
    fetch(`/api/agents/${encodeURIComponent(selectedAdminAgentId)}/files/${encodeURIComponent(filename)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            content: document.getElementById('agent-core-editor').value,
            revision: selectedCoreRevision,
            user_id: typeof currentUserId === 'function' ? currentUserId() : undefined,
        }),
    }).then(async r => ({ ok: r.ok, data: await r.json() })).then(({ ok, data }) => {
        if (!ok || data.status !== 'success') throw new Error(data.message || t('agents_save_failed'));
        selectedCoreRevision = data.revision;
        _paintCoreFileStatus('ok', t('agents_saved'));
    }).catch(err => {
        _paintCoreFileStatus('error', err.message);
    }).finally(() => {
        if (btn) btn.disabled = false;
    });
}

// =====================================================================
// 用户个人档案 USER.md（users/<user_id>/USER.md）
// =====================================================================

/** 切换右侧面板：'agent' 显示智能体详情，'user' 显示 USER.md。 */
function _setAgentDetailMode(mode) {
    const showUser = mode === 'user';
    document.getElementById('agent-detail-agent')?.classList.toggle('hidden', showUser);
    document.getElementById('agent-detail-user-profile')?.classList.toggle('hidden', !showUser);
}

function _userProfileTarget(userId) {
    const id = String(userId || '').trim();
    if (!id) return null;
    const user = typeof userById === 'function' ? userById(id) : null;
    return user || { id, name: id };
}

function renderUserProfileIdentity(user) {
    const identity = document.getElementById('agent-user-profile-identity');
    if (!identity) return;
    const name = user.name || user.id;
    const initial = typeof avatarInitial === 'function' ? avatarInitial(name) : '';
    identity.innerHTML = `
        <span class="agents-person-avatar agents-person-avatar-lg">${initial ? escapeHtml(initial) : '<i class="fas fa-user"></i>'}</span>
        <div class="min-w-0">
            <div class="text-lg font-semibold text-slate-800 dark:text-slate-100 truncate">${escapeHtml(name)}</div>
            <div class="flex items-center gap-1 text-xs text-slate-400 min-w-0">
                <span class="font-mono truncate">ID: ${escapeHtml(user.id)} · USER.md</span>
            </div>
        </div>`;
}

function setUserProfileViewMode(mode) {
    userProfileViewMode = mode === 'preview' ? 'preview' : 'edit';
    document.querySelectorAll('#agent-user-profile-mode .agent-seg-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.mode === userProfileViewMode);
    });
    const editor = document.getElementById('user-profile-editor');
    const preview = document.getElementById('user-profile-preview');
    if (!editor || !preview) return;
    if (userProfileViewMode === 'preview') {
        preview.innerHTML = renderMarkdown(editor.value || '');
        if (typeof applyHighlighting === 'function') applyHighlighting(preview);
        editor.classList.add('hidden');
        preview.classList.remove('hidden');
    } else {
        preview.classList.add('hidden');
        editor.classList.remove('hidden');
    }
}

function loadUserProfile(userId) {
    _paintUserProfileStatus('pending', '…');
    fetch(`/api/users/${encodeURIComponent(userId)}/profile`)
        .then(r => r.json()).then(data => {
            if (data.status !== 'success') {
                throw new Error(data.message || t('agents_user_profile_load_failed'));
            }
            // 响应回来前用户可能已切到别人的档案，丢弃过期结果。
            if (selectedUserProfileId !== userId) return;
            selectedUserProfileRevision = data.revision || '';
            const editor = document.getElementById('user-profile-editor');
            if (editor) editor.value = data.content || '';
            const label = document.getElementById('user-profile-label');
            if (label) {
                label.textContent = `${data.user_id || userId} / ${data.filename || 'USER.md'}`;
            }
            _paintUserProfileStatus('pending', '');
            if (userProfileViewMode === 'preview') setUserProfileViewMode('preview');
        }).catch(err => {
            if (selectedUserProfileId === userId) {
                _paintUserProfileStatus('error', err.message || t('agents_user_profile_load_failed'));
            }
        });
}

function openUserProfile(userId) {
    const user = _userProfileTarget(userId);
    const detail = document.getElementById('agent-detail');
    if (!user || !detail) return;
    selectedAdminAgentId = '';
    selectedUserProfileId = user.id;
    selectedUserProfileRevision = '';
    _setAgentDetailMode('user');
    renderUserProfileIdentity(user);
    setUserProfileViewMode('edit');
    const editor = document.getElementById('user-profile-editor');
    if (editor) editor.value = '';
    const label = document.getElementById('user-profile-label');
    if (label) label.textContent = `${user.id} / USER.md`;
    detail.classList.remove('hidden');
    renderAgentsGrid();
    loadUserProfile(user.id);
}

function saveUserProfile() {
    if (!selectedUserProfileId) return;
    const userId = selectedUserProfileId;
    const editor = document.getElementById('user-profile-editor');
    const btn = document.getElementById('user-profile-save-btn');
    _paintUserProfileStatus('pending', '…');
    if (btn) btn.disabled = true;
    fetch(`/api/users/${encodeURIComponent(userId)}/profile`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            content: editor ? editor.value : '',
            revision: selectedUserProfileRevision,
        }),
    }).then(async r => ({ ok: r.ok, data: await r.json() })).then(({ ok, data }) => {
        if (!ok || data.status !== 'success') throw new Error(data.message || t('agents_save_failed'));
        if (selectedUserProfileId !== userId) return;
        selectedUserProfileRevision = data.revision || '';
        _paintUserProfileStatus('ok', t('agents_saved'));
        if (userProfileViewMode === 'preview') setUserProfileViewMode('preview');
    }).catch(err => {
        if (selectedUserProfileId === userId) {
            _paintUserProfileStatus('error', err.message || t('agents_save_failed'));
        }
    }).finally(() => {
        if (btn) btn.disabled = false;
    });
}

async function startChatWithAgent(agentId) {
    if (!agentId || !await newChat(true, '', agentId)) return;
    renderComposerIdentity();
}

function conversationHasMessages() {
    return !!document.querySelector('#chat-messages .user-message-group, #chat-messages .bot-message-group');
}

/** A roster of one behaves exactly like the console did before Agents existed:
 *  no face on the composer, no faces in the session list, no @ mentions. */
function multiAgentMode() {
    return enabledAgents().length > 1;
}

/** True once this conversation holds more than its owner. Until then it is an
 *  ordinary chat and is drawn like one. */
function sharedConversation() {
    return multiAgentMode() && currentTeamIds().length > 0;
}

// Who is answering each in-flight request, as reported when it was accepted.
// Lets a streaming bubble carry the right name before anything is persisted.
const _liveSpeakers = {};

function rememberLiveSpeaker(data) {
    if (data && data.request_id && data.speaker) {
        _liveSpeakers[data.request_id] = data.speaker;
    }
}

/** Repaint a still-visible loading indicator with the resolved speaker's face,
 *  once /message has said who took the turn. No-op if streaming already
 *  replaced the dots with a bubble. */
function setLoadingSpeaker(loadingEl, requestId) {
    if (!loadingEl || !loadingEl.isConnected) return;
    const face = loadingEl.querySelector('.bot-face');
    if (face) face.innerHTML = agentAvatarHTML(liveSpeakerAgent(requestId), 32);
}

/** The Agent to draw on a reply, or null to keep the product's own face. */
function botSpeakerAgent(msg, requestId) {
    if (!sharedConversation()) return null;
    const id = (msg && msg.extras && msg.extras.agent_id)
        || (requestId && _liveSpeakers[requestId])
        || activeAgentId;
    return findAgent(id) || null;
}

/** The Agent answering a live request, for the streaming bubble and the loading
 *  dots. Unlike botSpeakerAgent this also resolves in a solo chat, so a single
 *  Agent's own uploaded avatar shows while it streams instead of the logo. */
function liveSpeakerAgent(requestId) {
    const id = (requestId && _liveSpeakers[requestId]) || activeAgentId;
    return findAgent(id) || null;
}

/** Turn a written-out mention into a chip, so a name reads as a name instead
 *  of as an id someone pasted. Runs on the rendered bubble rather than on the
 *  markdown source, which keeps code spans untouched. */
function highlightMentions(root) {
    const roster = sessionRoster();
    if (!root || roster.length < 2) return;
    const byLabel = new Map();
    roster.forEach(agent => {
        [agent.name, agent.id].forEach(label => {
            if (label) byLabel.set(String(label).toLowerCase(), agent);
        });
    });
    const alternation = Array.from(byLabel.keys())
        .sort((a, b) => b.length - a.length)
        .map(label => label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
        .join('|');
    const re = new RegExp('@(' + alternation + ')' + MENTION_BOUNDARY, 'gi');

    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
        acceptNode: node => node.parentElement
            && node.parentElement.closest('code, pre, .mention-tag')
            ? NodeFilter.FILTER_REJECT
            : NodeFilter.FILTER_ACCEPT,
    });
    const targets = [];
    let node;
    while ((node = walker.nextNode())) {
        re.lastIndex = 0;
        if (re.test(node.nodeValue)) targets.push(node);
    }
    targets.forEach(text => {
        const value = text.nodeValue;
        const frag = document.createDocumentFragment();
        let cursor = 0;
        let match;
        re.lastIndex = 0;
        while ((match = re.exec(value))) {
            if (match.index > cursor) {
                frag.appendChild(document.createTextNode(value.slice(cursor, match.index)));
            }
            const agent = byLabel.get(match[1].toLowerCase());
            const tag = document.createElement('span');
            tag.className = 'mention-tag';
            if (agent) {
                // A chip that looks like the teammate it names: their face, then
                // their name. Falls back to plain text for an unknown label.
                tag.innerHTML = `<span class="mention-tag-face">${agentAvatarHTML(agent, 16)}</span><span class="mention-tag-name">${escapeHtml(agent.name || agent.id)}</span>`;
            } else {
                tag.textContent = '@' + match[1];
            }
            frag.appendChild(tag);
            cursor = match.index + match[0].length;
        }
        if (cursor < value.length) {
            frag.appendChild(document.createTextNode(value.slice(cursor)));
        }
        text.parentNode.replaceChild(frag, text);
    });
}

function renderComposerIdentity() {
    const wrap = document.getElementById('composer-identity');
    const btn = document.getElementById('composer-agent-btn');
    if (!wrap || !btn) return;
    // A single-Agent install keeps the composer exactly as it always was: no
    // avatar, no menu. The identity chip only appears once there is more than
    // one Agent and thus an actual choice to make.
    if (!multiAgentMode()) {
        wrap.classList.add('hidden');
        document.getElementById('composer-agent-menu')?.classList.add('hidden');
        return;
    }
    wrap.classList.remove('hidden');
    let agent = findAgent(activeAgentId);
    if (!agent || !canUseAgent(agent)) {
        activeAgentId = defaultAgentId;
        localStorage.setItem('cow_active_agent', activeAgentId);
        agent = findAgent(activeAgentId) || { id: activeAgentId || 'Agent', name: activeAgentId || 'Agent' };
    }
    const others = currentTeamIds().length;
    btn.innerHTML = agentAvatarHTML(agent, 22)
        + (others ? `<span class="composer-agent-count">${others + 1}</span>` : '');
    const face = btn.querySelector('.agent-avatar');
    if (face) face.id = 'composer-agent-avatar';
    // The owner can only be swapped before the first turn, but joining is
    // allowed at any point, so the button itself never goes dead.
    btn.classList.toggle('locked', conversationHasMessages());
    btn.dataset.tooltip = agent.name || agent.id;
}

function toggleComposerAgentMenu(event) {
    event.stopPropagation();
    const menu = document.getElementById('composer-agent-menu');
    if (!menu) return;
    if (!menu.classList.contains('hidden')) {
        menu.classList.add('hidden');
        return;
    }
    _closeComposerMenus(menu);
    renderComposerAgentMenu();
    menu.classList.remove('hidden');
}

function composerAgentLabel(agent) {
    // 会话成员摘要不含归属，按智能体 ID 查完整资料，避免同名时标错用户。
    const ownerId = agent.user_id || findAgent(agent.id)?.user_id;
    const owner = ownerId ? (userById(ownerId)?.name || ownerId) : '';
    const name = agent.name || agent.id;
    return `<span class="flex flex-1 min-w-0 items-baseline gap-1.5">
        <span class="truncate" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
        ${owner ? `<small class="shrink-0 max-w-[45%] truncate text-[11px] text-slate-500 dark:text-slate-400" title="${escapeHtml(owner)}">${escapeHtml(owner)}</small>` : ''}
    </span>`;
}

/** Paint the agent menu's body from the current roster / team. Kept separate
 *  from the open/close toggle so an invite or removal can refresh the list in
 *  place — the menu stays open, the +/× flips, and the user can keep going. */
function renderComposerAgentMenu() {
    const menu = document.getElementById('composer-agent-menu');
    if (!menu) return;
    const taken = new Set(currentTeamIds());
    const members = (_sessCfg && _sessCfg.team && _sessCfg.team.members) || [];
    const sections = [];

    // A solo chat only shows who it is talking to right now — the current
    // Agent, and just that one. Switching to a different Agent (which would
    // silently start a fresh conversation) was more confusing than useful, so
    // the roster is gone; adding teammates below is how you bring others in.
    if (!sharedConversation()) {
        const current = findAgent(activeAgentId)
            || { id: activeAgentId, name: activeAgentId };
        sections.push(
            `<div class="composer-menu-title">${escapeHtml(t('composer_current_agent'))}</div>`
            + `<div class="composer-menu-item agent-row current">
                    ${agentAvatarHTML(current, 24)}
                    ${composerAgentLabel(current)}
                    <i class="fas fa-check ml-auto text-[11px]"></i>
                </div>`
        );
    }

    // 添加会话成员时只列出当前用户自己的智能体/分身，其他人的智能体不在此处邀请。
    const candidates = enabledAgents().filter(a =>
        agentBelongsToCurrentUser(a) && a.id !== activeAgentId && !taken.has(a.id));

    // A group chat lists everyone in the conversation, host first. The host is
    // the main Agent (owner) and is shown with a "main Agent" badge and no
    // remove control — it cannot be dropped from its own conversation. The
    // teammates below it are removable. A separate section further down offers
    // who can still be pulled in.
    if (sharedConversation()) {
        const owner = findAgent(activeAgentId)
            || { id: activeAgentId, name: activeAgentId };
        const ownerRow = `
            <div class="composer-menu-item agent-row joined is-owner">
                ${agentAvatarHTML(owner, 24)}
                ${composerAgentLabel(owner)}
                <span class="composer-menu-badge owner-badge ml-auto shrink-0">${escapeHtml(t('composer_agent_owner'))}</span>
            </div>`;
        const joined = members.filter(m => m.id !== activeAgentId).map(m => `
            <button type="button" class="composer-menu-item agent-row joined"
                    onclick="removeTeamMember('${escapeHtml(m.id)}')" title="${escapeHtml(t('team_remove'))}">
                ${agentAvatarHTML(m, 24)}
                ${composerAgentLabel(m)}
                <i class="fas fa-check ml-auto text-[11px] joined-check"></i>
                <i class="fas fa-xmark ml-auto text-[11px] joined-remove"></i>
            </button>`).join('');
        sections.push(
            `<div class="composer-menu-title">${escapeHtml(t('team_members'))}</div>${ownerRow}${joined}`
        );
    }

    const invitable = candidates.map(agent => `
        <button type="button" class="composer-menu-item agent-row"
                onclick="inviteTeamMember('${escapeHtml(agent.id)}')">
            ${agentAvatarHTML(agent, 24)}
            <span>${escapeHtml(agent.name)}</span>
            <i class="fas fa-plus ml-auto text-[11px] text-slate-400"></i>
        </button>`).join('');
    if (invitable) {
        sections.push(
            `<div class="composer-menu-title">${escapeHtml(t('team_invite'))}</div>${invitable}`
        );
    }

    // Always offer a way to make a new Agent, so a single-Agent user discovers
    // the team feature straight from the composer.
    sections.push(
        `<button type="button" class="composer-menu-item agent-row composer-menu-create"
                onclick="openAgentCreateFromComposer()">
            <span class="composer-menu-create-icon"><i class="fas fa-plus"></i></span>
            <span>${escapeHtml(t('agents_create'))}</span>
        </button>`
    );

    menu.innerHTML = sections.join('<div class="composer-menu-sep"></div>');
}

/** Jump from the composer straight into agent creation: close the menu, land on
 *  the team tab, and open the create form. */
function openAgentCreateFromComposer() {
    document.getElementById('composer-agent-menu')?.classList.add('hidden');
    navigateTo('agents');
    if (typeof openAgentCreateForm === 'function') openAgentCreateForm();
}

function inviteTeamMember(agentId) {
    // Keep the menu open so the invited Agent visibly moves from "+ add" to the
    // "× remove" list, and the user can invite several in a row without having
    // to reopen it each time.
    addTeamMember(agentId).then(refreshComposerAgentMenuIfOpen);
}

/** Everyone addressable in this conversation, owner first. */
function sessionRoster() {
    const owner = findAgent(activeAgentId);
    const members = (_sessCfg && _sessCfg.team && _sessCfg.team.members) || [];
    const roster = owner ? [owner] : [];
    members.forEach(m => {
        if (!roster.some(a => a.id === m.id)) roster.push(findAgent(m.id) || m);
    });
    return roster;
}

/** The teammate a message hands the turn to, or '' for nobody.
 *  Mirrors the server's rule: a leading mention only. */
function addressedAgentId(text) {
    const stripped = String(text || '').replace(/^\s+/, '');
    if (!stripped.startsWith('@')) return '';
    const labels = [];
    sessionRoster().forEach(agent => {
        [agent.name, agent.id].forEach(label => {
            if (label) labels.push([String(label), agent.id]);
        });
    });
    labels.sort((a, b) => b[0].length - a[0].length);
    for (const [label, id] of labels) {
        const re = new RegExp('^@' + label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + MENTION_BOUNDARY, 'i');
        // The owner is addressable too; the server treats "@owner" as the owner
        // simply taking the turn, so no special-casing here.
        if (re.test(stripped)) return id;
    }
    return '';
}

function mentionedAgentIds(text) {
    const id = addressedAgentId(text);
    return id ? [id] : [];
}

function currentTeamIds() {
    return ((_sessCfg && _sessCfg.team && _sessCfg.team.members) || []).map(m => m.id);
}

function setTeamMembers(ids) {
    const unique = Array.from(new Set(ids.filter(id => id && id !== activeAgentId)));
    return fetch(`/api/sessions/${encodeURIComponent(sessionId)}/settings`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ members: unique.length ? unique : null }),
    }).then(r => r.json()).then(data => {
        if (data.status === 'success') {
            _sessCfg = { model: data.model, permission: data.permission, team: data.team };
            renderComposerIdentity();
            // Inviting or removing someone changes whether one model can speak
            // for this conversation, and whether @ can address an Agent.
            _renderModelChip();
            _renderInputPlaceholder();
            // Keep the session list's faces in step with the roster we just
            // changed, which it cannot read from the API until the first message.
            if (typeof setSessionParticipants === 'function') {
                setSessionParticipants(sessionId, data.team);
            }
        }
    });
}

function addTeamMember(agentId) {
    if (!agentId || agentId === activeAgentId) return Promise.resolve();
    const ids = currentTeamIds();
    if (ids.includes(agentId)) return Promise.resolve();
    return setTeamMembers([...ids, agentId]);
}

function removeTeamMember(agentId) {
    return setTeamMembers(currentTeamIds().filter(id => id !== agentId))
        .then(refreshComposerAgentMenuIfOpen);
}

/** Repaint the agent menu if it is still open, so add/remove show immediately. */
function refreshComposerAgentMenuIfOpen() {
    const menu = document.getElementById('composer-agent-menu');
    if (menu && !menu.classList.contains('hidden')) renderComposerAgentMenu();
}

async function syncTeamFromText(text) {
    const extra = mentionedAgentIds(text);
    if (!extra.length) return;
    await setTeamMembers([...currentTeamIds(), ...extra]);
}

// Point a channel instance at an Agent. Binding lives on the instance itself
// (channel_instances[].agent_id); an empty agentId means "follow the default
// Agent". instanceId defaults to the channel type for a single-instance channel.
function bindChannelAgent(channelType, agentId, instanceId, members) {
    const defaultId = defaultAgentId;
    const bound = (agentId && agentId !== defaultId) ? agentId : '';
    const iid = instanceId || channelType;
    const payload = {
        action: 'bind_channel_instance',
        channel_type: channelType,
        instance_id: iid,
        agent_id: bound,
    };
    // Only send members when we mean to set the team; omitting it leaves the
    // stored roster untouched (a plain owner-only rebind).
    if (Array.isArray(members)) payload.members = members;
    return fetch('/api/agents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    }).then(r => r.json()).then(data => {
        if (data.status !== 'success') throw new Error(data.message || 'Save failed');
        // Rebinding is a hot swap on the server (no channel restart), and the
        // dropdown already reflects the new value locally, so only the roster
        // catalog needs refreshing. Re-rendering the channels view here would
        // rebuild the cards and reset the scan/manual tab state for no reason.
        if (Array.isArray(channelInstancesView)) {
            const rec = channelInstancesView.find(i => i.instance_id === iid);
            if (rec) {
                rec.agent_id = bound;
                if (data.result && Array.isArray(data.result.members)) {
                    rec.members = data.result.members.slice();
                }
            }
        }
        return loadAgentCatalog();
    }).catch(err => _wsToast(err.message));
}

function channelBoundAgentId(channelType) {
    const inst = channelInstances.find(i =>
        (i.channel_type || '').toLowerCase() === channelType
    );
    return inst ? (inst.agent_id || '') : '';
}

// 记忆页只能查看当前模拟用户自己的智能体；上次选择按用户分别记忆。
function memorySelectableAgents() {
    if (typeof agentBelongsToCurrentUser !== 'function') return agentCatalog.slice();
    return agentCatalog.filter(agentBelongsToCurrentUser);
}

function memoryAgentStorageKey() {
    const uid = typeof currentUserId === 'function' ? currentUserId() : '';
    // 默认用户沿用旧 key，升级后不丢之前记住的智能体。
    if (!uid || (typeof DEFAULT_USER_ID !== 'undefined' && uid === DEFAULT_USER_ID)) {
        return 'cow_memory_agent';
    }
    return `cow_memory_agent:${uid}`;
}

let memoryAgentId = '';

function syncMemoryAgentSelection() {
    const key = memoryAgentStorageKey();
    const own = memorySelectableAgents();
    let stored = '';
    try { stored = localStorage.getItem(key) || ''; } catch (_) { /* 隐私模式 */ }
    memoryAgentId = stored && own.some(a => a.id === stored) ? stored : '';
    if (!memoryAgentId && stored) {
        try { localStorage.removeItem(key); } catch (_) { /* 隐私模式 */ }
    }
}

function viewingMemoryAgentId() {
    const own = memorySelectableAgents();
    if (memoryAgentId && own.some(a => a.id === memoryAgentId)) return memoryAgentId;
    const activeOwn = own.find(a => a.id === activeAgentId);
    if (activeOwn) return activeOwn.id;
    return own.length ? own[0].id : '';
}

function renderMemoryAgentSelect() {
    const el = document.getElementById('memory-agent-select');
    if (!el) return;
    const own = memorySelectableAgents();
    if (!own.length) {
        initDropdown(el, [], '', null, { withAvatar: true, placeholder: t('memory_no_own_agent') });
        return;
    }
    const current = viewingMemoryAgentId();
    const options = own.map(a => ({ value: a.id, label: a.name || a.id, agent: a }));
    initDropdown(el, options, current, (value) => selectMemoryAgent(value), { withAvatar: true });
}

function selectMemoryAgent(agentId) {
    memoryAgentId = agentId;
    try { localStorage.setItem(memoryAgentStorageKey(), agentId); } catch (_) { /* 隐私模式 */ }
    closeMemoryViewer();
    loadMemoryView(1);
}

