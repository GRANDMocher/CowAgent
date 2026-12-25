/* Membership lives on the project. Pending requests are private to their two users. */
let memberProjectPath = '';
let projectRequests = [];
let projectRequestSeq = 0;

function projectInboxRequests() {
    return projectRequests.filter(req => req.recipient === currentUserId());
}

function resetProjectUser() {
    closeProjectMembers();
    closeNewChatAgentModal();
    projectRequests = [];
    _renderSessionList();
    refreshProjectRequests();
}

async function refreshProjectRequests() {
    const seq = ++projectRequestSeq;
    const user = currentUserId();
    try {
        const res = await fetch('/api/projects/collaboration');
        const data = await res.json();
        if (seq !== projectRequestSeq || user !== currentUserId() || data.status !== 'success') return;
        const next = data.requests || [];
        if (JSON.stringify(next) === JSON.stringify(projectRequests)) return;
        // An invitation or application may have been accepted in another browser.
        const settled = projectRequests.some(req => !next.some(r => r.id === req.id));
        projectRequests = next;
        if (settled) {
            // Finish any in-flight list read before asking for the new roster.
            if (_sessionLoading) _sessionDoneQueue.push(() => loadSessionList());
            else loadSessionList();
        }
        renderProjectMembers();
        renderApprovalInbox(approvalPending);
    } catch (_) { /* Keep the last snapshot until the next inbox poll. */ }
}

async function sendProjectAction(button, payload) {
    const user = currentUserId();
    button.disabled = true;
    try {
        const res = await fetch('/api/projects/collaboration', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (user !== currentUserId()) return;
        if (data.status !== 'success') throw new Error(data.message || t('session_settings_failed'));
        await refreshProjectRequests();
        if (user !== currentUserId()) return;
        const sent = payload.action === 'invite' || payload.action === 'apply';
        if (!sent) _wsToast(t(payload.action === 'accept' ? 'project_accepted' : 'project_declined'));
        else if (memberProjectPath === payload.path) document.getElementById('project-members-status').textContent = t('project_sent');
    } catch (error) {
        if (user === currentUserId()) {
            _wsToast(error.message);
            refreshProjectRequests();
        }
    } finally {
        button.disabled = false;
    }
}

function openProjectMembers(path) {
    memberProjectPath = path;
    document.getElementById('project-members-status').textContent = '';
    document.getElementById('project-members-modal').classList.remove('hidden');
    renderProjectMembers();
    refreshProjectRequests();
    loadSessionList();
    loadUserCatalog().then(renderProjectMembers);
}

function closeProjectMembers() {
    memberProjectPath = '';
    document.getElementById('project-members-modal').classList.add('hidden');
}

document.addEventListener('keydown', event => {
    if (memberProjectPath && event.key === 'Escape') closeProjectMembers();
});

function renderProjectMembers() {
    if (!memberProjectPath) return;
    const project = _sessionProjects.find(p => p.path === memberProjectPath);
    if (!project) return closeProjectMembers();
    const owner = _sessionCreatorId(project);
    const mine = owner === currentUserId();
    const members = [owner, ...(project.collaborator_ids || [])];
    const pending = projectRequests.filter(r => r.path === project.path);
    document.getElementById('project-members-status').textContent = '';
    document.getElementById('project-members-title').textContent = t(mine ? 'project_invite' : 'project_members');
    document.getElementById('project-members-name').textContent = project.name;
    const list = document.getElementById('project-members-list');
    list.replaceChildren();
    const row = (id, label) => {
        const item = document.createElement('div');
        item.className = 'team-chat-row project-member';
        item.title = userLabel(id);
        item.innerHTML = `<i class="fas fa-user text-slate-400"></i><span class="team-chat-name">${escapeHtml(_sessionCreatorName(id))}</span>`;
        if (label) {
            const role = document.createElement('span');
            role.className = 'agent-field-hint';
            role.textContent = label;
            item.appendChild(role);
        }
        list.appendChild(item);
        return item;
    };
    members.forEach(id => row(id, t(id === owner ? 'project_owner' : 'project_collaborator')));
    const apply = document.getElementById('project-apply');
    apply.classList.toggle('hidden', members.includes(currentUserId()) || pending.length > 0);
    apply.onclick = () => sendProjectAction(apply, { action: 'apply', path: project.path });
    const pendingLabel = req => t(req.recipient === currentUserId() ? 'project_check_inbox' : 'project_pending');
    if (!mine) {
        if (pending.length) document.getElementById('project-members-status').textContent = pendingLabel(pending[0]);
        return;
    }
    userCatalog.filter(u => !members.includes(u.id)).forEach(user => {
        const req = pending.find(r => r.recipient === user.id || r.sender === user.id);
        const item = row(user.id, req && pendingLabel(req));
        if (req) return;
        const invite = document.createElement('button');
        invite.className = 'agent-btn agent-btn-sm agent-btn-text';
        invite.textContent = t('project_send_invite');
        invite.onclick = () => sendProjectAction(invite, { action: 'invite', path: project.path, target: user.id });
        item.appendChild(invite);
    });
}

function projectInboxItem(request) {
    const el = document.createElement('div');
    el.className = 'inbox-item project-request';
    const message = t(request.kind === 'invite' ? 'project_invitation' : 'project_application')
        .replace('{name}', _sessionCreatorName(request.sender));
    el.innerHTML = `
        <div class="inbox-task-head"><i class="fas fa-folder inbox-task-icon"></i>
            <span class="inbox-task-title">${escapeHtml(request.name)}</span></div>
        <div class="approval-block">
            <div class="approval-block-head">${escapeHtml(message)}</div>
            <div class="approval-actions">
                <button class="board-btn board-btn-primary" data-action="accept">${escapeHtml(t('project_accept'))}</button>
                <button class="board-btn board-btn-ghost" data-action="decline">${escapeHtml(t('project_decline'))}</button>
            </div>
        </div>`;
    el.querySelectorAll('button').forEach(btn => {
        btn.onclick = event => {
            event.stopPropagation();
            sendProjectAction(btn, { action: btn.dataset.action, path: request.path, request_id: request.id });
        };
    });
    return el;
}
