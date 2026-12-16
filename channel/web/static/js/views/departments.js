/* 团队 - 部门人员：部门列表、成员（模拟用户）归属、新建部门与添加人员弹窗。
   部门名单对所有模拟用户共享；当前用户所属的部门置顶，切换用户或新增
   用户后由外部调用 refreshDepartmentsForCurrentUser 刷新。 */

let departmentCatalog = [];
let departmentCatalogLoaded = false;
let departmentAddTargetId = '';
const DEPARTMENT_COLLAPSED_KEY = 'cow_departments_collapsed';

/** 拉取全部部门（所有用户共享）；force 为 true 时忽略缓存重新请求。 */
function ensureDepartmentCatalog(force) {
    if (departmentCatalogLoaded && !force) return Promise.resolve(departmentCatalog);
    return fetch('/api/departments')
        .then(r => r.json())
        .then(data => {
            if (data.status !== 'success') throw new Error(data.message || t('departments_action_failed'));
            departmentCatalog = Array.isArray(data.departments) ? data.departments : [];
            departmentCatalogLoaded = true;
            return departmentCatalog;
        });
}

function findDepartment(deptId) {
    return departmentCatalog.find(dept => dept.id === deptId) || null;
}

function departmentContainsCurrentUser(dept) {
    const uid = typeof currentUserId === 'function' ? currentUserId() : '';
    return !!uid && Array.isArray(dept && dept.members) && dept.members.includes(uid);
}

/** 全部部门：当前用户所属的排在最前，其余保持创建顺序。 */
function sortedDepartments() {
    const mine = [];
    const others = [];
    for (const dept of departmentCatalog) {
        (departmentContainsCurrentUser(dept) ? mine : others).push(dept);
    }
    return mine.concat(others);
}

function departmentMemberUsers(dept) {
    const result = [];
    for (const id of (dept && dept.members) || []) {
        const user = typeof userById === 'function' ? userById(id) : null;
        result.push(user || { id, name: id });
    }
    return result;
}

function _departmentCollapsedState() {
    try {
        const raw = JSON.parse(localStorage.getItem(DEPARTMENT_COLLAPSED_KEY) || '{}');
        return raw && typeof raw === 'object' ? raw : {};
    } catch (_) {
        return {};
    }
}

function _setDepartmentCollapsed(deptId, collapsed) {
    const state = _departmentCollapsedState();
    state[deptId] = !!collapsed;
    try { localStorage.setItem(DEPARTMENT_COLLAPSED_KEY, JSON.stringify(state)); } catch (_) { /* 隐私模式 */ }
}

function toggleDepartment(deptId) {
    const collapsed = !_departmentCollapsedState()[deptId];
    _setDepartmentCollapsed(deptId, collapsed);
    renderDepartmentsView();
}

function renderDepartmentsView() {
    const list = document.getElementById('departments-list');
    if (!list) return;
    const departments = sortedDepartments();
    if (!departments.length) {
        list.innerHTML = `<div class="departments-empty">
            <div class="departments-empty-icon"><i class="fas fa-sitemap"></i></div>
            <p class="departments-empty-title">${escapeHtml(t('departments_empty'))}</p>
            <p class="departments-empty-hint">${escapeHtml(t('departments_empty_hint'))}</p>
        </div>`;
        return;
    }
    const collapsedState = _departmentCollapsedState();
    const meId = typeof currentUserId === 'function' ? currentUserId() : '';
    list.innerHTML = departments.map(dept => {
        const collapsed = !!collapsedState[dept.id];
        const isMine = departmentContainsCurrentUser(dept);
        const members = departmentMemberUsers(dept);
        const memberRows = members.length
            ? members.map(user => {
                const isMe = user.id === meId;
                return `<div class="departments-member${isMe ? ' is-me' : ''}">
                    <span class="departments-user-avatar"><i class="fas fa-user"></i></span>
                    <div class="departments-member-main">
                        <span class="departments-member-name">${escapeHtml(user.name || user.id)}
                            ${isMe ? `<span class="departments-me-tag">${escapeHtml(t('departments_me'))}</span>` : ''}
                        </span>
                        <span class="departments-member-sub">${escapeHtml(user.id)}</span>
                    </div>
                    <button type="button" class="departments-icon-btn departments-member-remove"
                            onclick="removeDepartmentMember('${escapeHtml(dept.id)}','${escapeHtml(user.id)}')"
                            data-tooltip="${escapeHtml(t('departments_remove_member'))}" data-tip-float
                            aria-label="${escapeHtml(t('departments_remove_member'))}">
                        <i class="fas fa-xmark"></i>
                    </button>
                </div>`;
            }).join('')
            : `<div class="departments-member-empty">${escapeHtml(t('departments_members_empty'))}</div>`;
        return `<section class="departments-group${collapsed ? ' collapsed' : ''}${isMine ? ' is-mine' : ''}" data-dept-id="${escapeHtml(dept.id)}">
            <div class="departments-group-head">
                <button type="button" class="departments-group-toggle" onclick="toggleDepartment('${escapeHtml(dept.id)}')"
                        aria-expanded="${collapsed ? 'false' : 'true'}">
                    <i class="fas fa-chevron-down departments-caret"></i>
                    <i class="fas fa-building departments-group-icon"></i>
                    <span class="departments-group-name">${escapeHtml(dept.name)}</span>
                    <span class="departments-group-count">${members.length}</span>
                    ${isMine ? `<span class="departments-mine-badge">${escapeHtml(t('departments_mine'))}</span>` : ''}
                </button>
                <button type="button" class="departments-add-members-btn"
                        onclick="openDepartmentAddMembers('${escapeHtml(dept.id)}')">
                    <i class="fas fa-user-plus"></i>
                    <span>${escapeHtml(t('departments_add_members'))}</span>
                </button>
                <button type="button" class="departments-icon-btn departments-delete-btn"
                        onclick="deleteDepartment('${escapeHtml(dept.id)}')"
                        data-tooltip="${escapeHtml(t('departments_delete'))}" data-tip-float
                        aria-label="${escapeHtml(t('departments_delete'))}">
                    <i class="fas fa-trash-can"></i>
                </button>
            </div>
            <div class="departments-members">${memberRows}</div>
        </section>`;
    }).join('');
}

function loadDepartments() {
    // 成员名称来自用户清单；页面刷新后可能还没拉过就用到了。
    const usersReady = (typeof userCatalogLoaded !== 'undefined' && !userCatalogLoaded
            && typeof loadUserCatalog === 'function')
        ? Promise.resolve(loadUserCatalog()).catch(() => {})
        : Promise.resolve();
    return usersReady.then(() => ensureDepartmentCatalog(true))
        .then(() => {
            renderDepartmentsView();
            return { status: 'success', departments: departmentCatalog };
        })
        .catch(err => {
            const list = document.getElementById('departments-list');
            if (list) {
                list.innerHTML = `<div class="departments-empty">
                    <div class="departments-empty-icon"><i class="fas fa-triangle-exclamation"></i></div>
                    <p class="departments-empty-title">${escapeHtml(err.message || t('departments_action_failed'))}</p>
                </div>`;
            }
        });
}

function postDepartmentAction(payload) {
    const body = Object.assign({
        user_id: typeof currentUserId === 'function' ? currentUserId() : 'HumanUserMocher',
    }, payload || {});
    return fetch('/api/departments', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    }).then(r => r.json()).then(data => {
        if (data.status !== 'success') throw new Error(data.message || t('departments_action_failed'));
        if (Array.isArray(data.departments)) {
            departmentCatalog = data.departments;
            departmentCatalogLoaded = true;
        }
        return data;
    });
}

function departmentErrorMessage(message) {
    const raw = String(message || '');
    if (/already exists/i.test(raw)) return t('departments_name_exists');
    if (/department name is required/i.test(raw)) return t('departments_name_required');
    return raw || t('departments_action_failed');
}

// ---------------------------------------------------------------------
// 新建部门
// ---------------------------------------------------------------------
function openDepartmentCreate() {
    const overlay = document.getElementById('department-create-overlay');
    if (!overlay) return;
    closeDepartmentAddMembers();
    const name = document.getElementById('department-create-name');
    const status = document.getElementById('department-create-status');
    if (name) name.value = '';
    if (status) status.textContent = '';
    overlay.classList.remove('hidden');
    setTimeout(() => name && name.focus(), 0);
}

function closeDepartmentCreate() {
    document.getElementById('department-create-overlay')?.classList.add('hidden');
}

function submitDepartmentCreate() {
    const nameInput = document.getElementById('department-create-name');
    const status = document.getElementById('department-create-status');
    const submit = document.getElementById('department-create-submit');
    const name = (nameInput?.value || '').trim();
    if (status) status.textContent = '';
    if (!name) {
        if (status) status.textContent = t('departments_name_required');
        return;
    }
    if (departmentCatalog.some(dept => dept.name === name)) {
        if (status) status.textContent = t('departments_name_exists');
        return;
    }
    if (submit) submit.disabled = true;
    postDepartmentAction({ action: 'create', name })
        .then(data => {
            const created = data.department;
            if (created && created.id) _setDepartmentCollapsed(created.id, false);
            closeDepartmentCreate();
            renderDepartmentsView();
        })
        .catch(err => {
            if (status) status.textContent = departmentErrorMessage(err.message);
        })
        .finally(() => { if (submit) submit.disabled = false; });
}

// ---------------------------------------------------------------------
// 添加人员
// ---------------------------------------------------------------------
function openDepartmentAddMembers(deptId) {
    const dept = findDepartment(deptId);
    if (!dept) return;
    const overlay = document.getElementById('department-add-members-overlay');
    if (!overlay) return;
    closeDepartmentCreate();
    departmentAddTargetId = deptId;
    const title = document.getElementById('department-add-members-title');
    if (title) {
        title.textContent = t('departments_add_members_title').replace('{name}', dept.name);
        delete title.dataset.i18n;
    }
    const status = document.getElementById('department-add-members-status');
    if (status) status.textContent = '';
    const box = document.getElementById('department-add-members-list');
    const users = typeof userCatalog !== 'undefined' ? userCatalog : [];
    const membership = new Map();
    departmentCatalog.forEach(item => {
        (item.members || []).forEach(memberId => membership.set(memberId, item));
    });
    const inTarget = new Set(dept.members || []);
    if (box) {
        if (!users.length) {
            box.innerHTML = `<p class="departments-pick-empty">${escapeHtml(t('departments_no_candidates'))}</p>`;
        } else {
            box.innerHTML = users.map(user => {
                const isMember = inTarget.has(user.id);
                const otherDept = membership.get(user.id);
                const note = isMember
                    ? t('departments_in_dept')
                    : (otherDept ? t('departments_in_other').replace('{name}', otherDept.name) : '');
                return `<label class="departments-pick-row${isMember ? ' is-member' : ''}">
                    <input type="checkbox" class="departments-pick-check" value="${escapeHtml(user.id)}"
                           ${isMember ? 'checked disabled' : ''}>
                    <span class="departments-user-avatar departments-user-avatar-sm"><i class="fas fa-user"></i></span>
                    <span class="departments-pick-main">
                        <span class="departments-pick-name">${escapeHtml(user.name || user.id)}</span>
                        <span class="departments-pick-sub">${escapeHtml(user.id)}${note ? ` · ${escapeHtml(note)}` : ''}</span>
                    </span>
                </label>`;
            }).join('');
        }
    }
    overlay.classList.remove('hidden');
}

function closeDepartmentAddMembers() {
    departmentAddTargetId = '';
    document.getElementById('department-add-members-overlay')?.classList.add('hidden');
}

function submitDepartmentAddMembers() {
    const status = document.getElementById('department-add-members-status');
    const submit = document.getElementById('department-add-members-submit');
    const deptId = departmentAddTargetId;
    if (!deptId) return;
    if (status) status.textContent = '';
    const ids = Array.from(document.querySelectorAll('#department-add-members-list .departments-pick-check:not(:disabled)'))
        .filter(box => box.checked)
        .map(box => box.value);
    if (!ids.length) {
        if (status) status.textContent = t('departments_pick_members_required');
        return;
    }
    if (submit) submit.disabled = true;
    postDepartmentAction({ action: 'add_members', id: deptId, member_ids: ids })
        .then(() => {
            _setDepartmentCollapsed(deptId, false);
            closeDepartmentAddMembers();
            renderDepartmentsView();
        })
        .catch(err => {
            if (status) status.textContent = departmentErrorMessage(err.message);
        })
        .finally(() => { if (submit) submit.disabled = false; });
}

// ---------------------------------------------------------------------
// 移除成员 / 删除部门
// ---------------------------------------------------------------------
function removeDepartmentMember(deptId, memberId) {
    postDepartmentAction({ action: 'remove_member', id: deptId, member_id: memberId })
        .then(() => renderDepartmentsView())
        .catch(err => alert(departmentErrorMessage(err.message)));
}

function deleteDepartment(deptId) {
    const dept = findDepartment(deptId);
    if (!dept) return;
    showConfirmDialog({
        title: t('departments_delete_title'),
        message: t('departments_delete_confirm').replace('{name}', dept.name),
        okText: t('departments_delete'),
        cancelText: t('cancel'),
        onConfirm: () => {
            postDepartmentAction({ action: 'delete', id: deptId })
                .then(() => renderDepartmentsView())
                .catch(err => alert(departmentErrorMessage(err.message)));
        },
    });
}

// 切换/新增模拟用户时刷新本页：关闭弹窗，按新用户重排置顶部门。
function refreshDepartmentsForCurrentUser() {
    closeDepartmentCreate();
    closeDepartmentAddMembers();
    renderDepartmentsView();
}

// 键盘交互：输入框回车提交、Esc 关闭弹窗。
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
        if (!document.getElementById('department-create-overlay')?.classList.contains('hidden')) {
            closeDepartmentCreate();
        } else if (!document.getElementById('department-add-members-overlay')?.classList.contains('hidden')) {
            closeDepartmentAddMembers();
        }
        return;
    }
    if (e.key === 'Enter') {
        const target = e.target;
        if (target && target.id === 'department-create-name'
                && !document.getElementById('department-create-overlay')?.classList.contains('hidden')) {
            e.preventDefault();
            submitDepartmentCreate();
        }
    }
});
