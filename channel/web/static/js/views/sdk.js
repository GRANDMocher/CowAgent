// SDK connections use the existing external Agent roster. The CLI login is
// machine-wide, while each simulated user has their own Agents and memory.
const SDK_CODEX_KEY = 'sdk:codex'; // ':' cannot occur in a roster id.
let sdkLoadSeq = 0;

function sdkShowError(message) {
    const error = document.getElementById('sdk-error');
    error.querySelector('span').textContent = message;
    error.classList.toggle('hidden', !message);
}

function sdkCodexAgents() {
    return agentCatalog.filter(a => agentBelongsToCurrentUser(a) && a.engine?.preset === 'codex');
}

async function loadSdkView() {
    const seq = ++sdkLoadSeq;
    const list = document.getElementById('sdk-agents');
    const status = document.getElementById('sdk-codex-engine-status');
    sdkShowError('');
    list.textContent = t('board_loading');
    status.replaceChildren();
    try {
        const [roster] = await Promise.all([loadAgentCatalog(), loadEngineCatalog(true)]);
        if (seq !== sdkLoadSeq) return;
        const preset = enginePreset('codex');
        if (!roster || !preset) throw new Error(t('board_load_failed'));

        renderEngineStatus('sdk-codex', SDK_CODEX_KEY);
        const agents = sdkCodexAgents();
        list.innerHTML = agents.map(sdkAgentRow).join('');
        if (!agents.some(a => agentKind(a) === 'agent')) {
            list.insertAdjacentHTML('beforeend', `
                <p class="text-sm leading-6 text-slate-600 dark:text-slate-300">${escapeHtml(t('sdk_core_hint'))}</p>
                <p class="mt-2 text-xs leading-5 text-slate-500 dark:text-slate-400">${escapeHtml(t('sdk_memory_hint'))}</p>
                <button type="button" class="agent-btn agent-btn-primary mt-4" onclick="createSdkCodex(this)"
                    ${preset.installed || preset.fallback ? '' : 'disabled'}>
                    <i class="fas fa-plus mr-1"></i>${escapeHtml(t('sdk_create'))}
                </button>`);
        }
    } catch (err) {
        if (seq !== sdkLoadSeq) return;
        list.replaceChildren();
        sdkShowError(err.message);
    }
}

function sdkAgentRow(agent) {
    const id = escapeHtml(agent.id);
    const engine = agent.engine;
    const details = [
        enginePermissionLabel(engine.permission_mode || 'workspace-write'),
        agentKind(agent) === 'avatar' ? 'AVATAR.md' : 'AGENT.md',
        t('agents_engine_share') + ' · ' + t(engine.share_assets === false ? 'agents_engine_share_off' : 'agents_engine_share_on'),
    ];
    return `<div class="flex flex-wrap items-center gap-3 py-2">
        ${agentAvatarHTML(agent, 32)}
        <div class="min-w-0 flex-1">
            <div class="text-sm font-medium truncate">${escapeHtml(agent.name)} ${agent.enabled ? '' : escapeHtml(t('agents_archived'))}</div>
            <div class="text-xs mt-1 text-slate-500 dark:text-slate-400">${escapeHtml(details.join(' / '))}</div>
        </div>
        <div class="flex gap-2">
            <button type="button" class="agent-btn agent-btn-ghost" onclick="if (navigateTo('agents') !== false) openAgentDetail('${id}')">${escapeHtml(t('sdk_manage'))}</button>
            ${agent.enabled ? `<button type="button" class="agent-btn agent-btn-primary" onclick="startChatWithAgent('${id}')">${escapeHtml(t('agents_chat'))}</button>` : ''}
        </div>
    </div>`;
}

async function createSdkCodex(button) {
    if (button.disabled || sdkCodexAgents().some(a => agentKind(a) === 'agent')) return;
    button.disabled = true;
    const seq = sdkLoadSeq;
    try {
        await engineApi({
            action: 'create', id: freeAgentId('codex'), name: 'Codex',
            user_id: currentUserId(), revision: rosterRevision,
            engine: { protocol: 'acp', preset: 'codex', permission_mode: 'read-only' },
        });
        if (seq === sdkLoadSeq) await loadSdkView();
    } catch (err) {
        if (seq === sdkLoadSeq) sdkShowError(err.message);
        button.disabled = false;
    }
}
