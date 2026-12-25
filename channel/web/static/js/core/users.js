/* 模拟用户切换（仅用于测试）：侧边栏用户下拉、添加用户弹窗。
   不是真正的登录：当前用户只保存在浏览器本地，智能体和分身的归属
   记录在各自的 user_id 上。 */

const DEFAULT_USER_ID = 'HumanUserMocher';
const DEFAULT_USER_NAME = 'Mocher';
const CURRENT_USER_KEY = 'cow_current_user_id';
let userCatalog = [{ id: DEFAULT_USER_ID, name: DEFAULT_USER_NAME }];
let userCatalogLoaded = false;
let userMenuOpen = false;

function userById(userId) {
    return userCatalog.find(u => u.id === userId) || null;
}

function currentUserId() {
    return localStorage.getItem(CURRENT_USER_KEY) || DEFAULT_USER_ID;
}

function currentUser() {
    return userById(currentUserId())
        || userById(DEFAULT_USER_ID)
        || userCatalog[0]
        || { id: DEFAULT_USER_ID, name: DEFAULT_USER_NAME };
}

/** 展示用：用户昵称 · ID；找不到用户时退回 ID。 */
function userLabel(userId) {
    const id = userId || DEFAULT_USER_ID;
    const user = userById(id);
    return (user && user.name && user.name !== id) ? `${user.name} · ${id}` : id;
}

function loadUserCatalog() {
    return fetch('/api/users')
        .then(r => r.json())
        .then(data => {
            if (data.status !== 'success') throw new Error(data.message || 'Failed to load users');
            const list = Array.isArray(data.users) ? data.users.filter(u => u && u.id) : [];
            if (list.length) userCatalog = list;
            userCatalogLoaded = true;
            if (!userById(currentUserId())) {
                localStorage.setItem(CURRENT_USER_KEY, DEFAULT_USER_ID);
            }
            renderUserSwitcher();
            // 会话列表可能先于用户清单渲染，拿到昵称后重绘创建者文字。
            if (typeof _renderSessionList === 'function'
                    && typeof _sessionItems !== 'undefined' && (_sessionItems.length || _sessionProjects.length)) {
                _renderSessionList();
            }
            if (typeof projectRequests !== 'undefined' && projectRequests.length) renderApprovalInbox(approvalPending);
            return data;
        })
        .catch(() => {
            renderUserSwitcher();
        });
}

function renderUserSwitcher() {
    const label = document.getElementById('user-switcher-label');
    if (!label) return;
    const user = currentUser();
    label.textContent = user.name || user.id;
    const sub = document.getElementById('user-switcher-sub');
    if (sub) sub.textContent = user.id;
    const button = document.getElementById('user-switcher');
    if (button) {
        if (typeof isSidebarCollapsed === 'function' && isSidebarCollapsed()) {
            button.setAttribute('data-tooltip', `${user.name || user.id} (${user.id})`);
        } else {
            button.removeAttribute('data-tooltip');
        }
    }
    if (userMenuOpen) renderUserMenu();
}

function renderUserMenu() {
    const box = document.getElementById('user-menu-list');
    if (!box) return;
    const activeId = currentUserId();
    box.innerHTML = userCatalog.map(user => {
        const on = user.id === activeId;
        return `<button type="button" class="instance-menu-item${on ? ' is-active' : ''}" role="menuitemradio" aria-checked="${on}"
                    onclick="switchUser('${escapeHtml(user.id)}')">
                    <span class="instance-menu-icon"><i class="fas fa-user"></i></span>
                    <span class="instance-menu-text"><span class="instance-menu-name">${escapeHtml(user.name || user.id)}</span>
                        <span class="instance-menu-sub">${escapeHtml(user.id)}</span></span>
                    ${on ? '<i class="fas fa-check instance-menu-check"></i>' : ''}
                </button>`;
    }).join('');
}

function toggleUserMenu(e) {
    if (e) e.stopPropagation();
    if (userMenuOpen) return closeUserMenu();
    if (typeof closeInstanceMenu === 'function') closeInstanceMenu();
    const menu = document.getElementById('user-menu');
    const anchor = document.getElementById('user-switcher');
    if (!menu || !anchor) return;
    userMenuOpen = true;
    renderUserMenu();
    const rect = anchor.getBoundingClientRect();
    const rail = typeof isSidebarCollapsed === 'function' && isSidebarCollapsed() && window.innerWidth >= 1024;
    menu.style.left = `${rail ? rect.right + 8 : rect.left}px`;
    menu.style.top = `${rail ? rect.top : rect.bottom + 4}px`;
    menu.style.width = `${Math.max(rail ? 0 : rect.width, 248)}px`;
    menu.classList.remove('hidden');
    anchor.setAttribute('aria-expanded', 'true');
    setTimeout(() => {
        document.addEventListener('click', _userMenuOutside);
        document.addEventListener('keydown', _userMenuEscape);
    });
}

function closeUserMenu() {
    userMenuOpen = false;
    document.getElementById('user-menu')?.classList.add('hidden');
    document.getElementById('user-switcher')?.setAttribute('aria-expanded', 'false');
    document.removeEventListener('click', _userMenuOutside);
    document.removeEventListener('keydown', _userMenuEscape);
}

function _userMenuOutside(e) {
    if (!document.getElementById('user-menu')?.contains(e.target)) closeUserMenu();
}

function _userMenuEscape(e) {
    if (e.key === 'Escape') closeUserMenu();
}

/** 切换当前模拟用户：只影响“智能体与分身”的归属展示。 */
function switchUser(userId) {
    if (!userById(userId)) return;
    localStorage.setItem(CURRENT_USER_KEY, userId);
    closeUserMenu();
    renderUserSwitcher();
    if (typeof menuRenderSidebar === 'function') menuRenderSidebar();
    if (typeof refreshAgentViewForCurrentUser === 'function') refreshAgentViewForCurrentUser();
    if (typeof refreshDepartmentsForCurrentUser === 'function') refreshDepartmentsForCurrentUser();
    if (typeof refreshConfigViewForCurrentUser === 'function') refreshConfigViewForCurrentUser();
    if (typeof refreshChannelsViewForCurrentUser === 'function') refreshChannelsViewForCurrentUser();
    if (currentView === 'sdk') loadSdkView();
    if (typeof refreshMemoryViewForCurrentUser === 'function') refreshMemoryViewForCurrentUser();
    if (typeof refreshTaskNotifyPrefsForCurrentUser === 'function') refreshTaskNotifyPrefsForCurrentUser();
    resetProjectUser();
    refreshTaskPermissions();
    // 会话的创建者权限与个人置顶随用户切换重新加载。
    if (typeof loadSessionList === 'function') loadSessionList();
}

function openUserAdd() {
    const overlay = document.getElementById('user-add-overlay');
    if (!overlay) return;
    closeUserMenu();
    const name = document.getElementById('user-add-name');
    const id = document.getElementById('user-add-id');
    const status = document.getElementById('user-add-status');
    if (name) name.value = '';
    if (id) id.value = '';
    if (status) status.textContent = '';
    overlay.classList.remove('hidden');
    setTimeout(() => name && name.focus(), 0);
}

function closeUserAdd() {
    document.getElementById('user-add-overlay')?.classList.add('hidden');
}

async function submitUserAdd() {
    const nameInput = document.getElementById('user-add-name');
    const idInput = document.getElementById('user-add-id');
    const status = document.getElementById('user-add-status');
    const name = (nameInput?.value || '').trim();
    const typedId = (idInput?.value || '').trim();
    if (status) status.textContent = '';
    if (!name) {
        if (status) status.textContent = t('users_name_required');
        return;
    }
    if (typedId) {
        if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(typedId)) {
            if (status) status.textContent = t('users_id_invalid');
            return;
        }
        if (userById(typedId)) {
            if (status) status.textContent = t('users_id_exists');
            return;
        }
    }
    try {
        const res = await fetch('/api/users', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action: 'create', name, id: typedId }),
        });
        const data = await res.json();
        if (data.status !== 'success') {
            const msg = data.message || t('users_add_failed');
            if (/already exists|duplicate/i.test(msg)) throw new Error(t('users_id_exists'));
            throw new Error(msg);
        }
        if (Array.isArray(data.users) && data.users.length) userCatalog = data.users;
        if (data.user && data.user.id) localStorage.setItem(CURRENT_USER_KEY, data.user.id);
        closeUserAdd();
        renderUserSwitcher();
        if (typeof menuRenderSidebar === 'function') menuRenderSidebar();
        if (typeof refreshAgentViewForCurrentUser === 'function') refreshAgentViewForCurrentUser();
        if (typeof refreshDepartmentsForCurrentUser === 'function') refreshDepartmentsForCurrentUser();
        if (typeof refreshConfigViewForCurrentUser === 'function') refreshConfigViewForCurrentUser();
        if (typeof refreshChannelsViewForCurrentUser === 'function') refreshChannelsViewForCurrentUser();
        if (currentView === 'sdk') loadSdkView();
        if (typeof refreshMemoryViewForCurrentUser === 'function') refreshMemoryViewForCurrentUser();
        if (typeof refreshTaskNotifyPrefsForCurrentUser === 'function') refreshTaskNotifyPrefsForCurrentUser();
        resetProjectUser();
        refreshTaskPermissions();
        // 新用户已自动创建默认智能体 CowAgent，重新拉取清单让它马上出现。
        if (typeof loadAgentCatalog === 'function') loadAgentCatalog();
        if (typeof loadSessionList === 'function') loadSessionList();
    } catch (err) {
        if (status) status.textContent = err.message || t('users_add_failed');
    }
}

document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !document.getElementById('user-add-overlay')?.classList.contains('hidden')) {
        closeUserAdd();
    }
});

renderUserSwitcher();
