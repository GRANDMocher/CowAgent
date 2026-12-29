const SDK_CODEX_KEY = 'sdk:codex'; // ':' cannot occur in a roster id.
let sdkLoadSeq = 0;
let sdkUsageCache = null;
let sdkUsageSeq = 0;

let sdkSavingMode = false;

function renderSdkToolMode() {
    const group = document.getElementById('sdk-tool-mode');
    group.disabled = sdkSavingMode;
    group.querySelectorAll('input').forEach(input => { input.checked = input.value === codexToolMode; });
}

async function saveSdkToolMode(mode) {
    if (sdkSavingMode || mode === codexToolMode) return;
    sdkSavingMode = true;
    document.getElementById('sdk-tool-mode').disabled = true;
    sdkShowError('');
    try {
        const result = await engineApi({ action: 'set_codex_tool_mode', mode });
        codexToolMode = result.codex_tool_mode;
        if (result.busy) {
            sdkShowError(t('sdk_tools_busy'));
        } else {
            // Each mode uses its own executable. Refresh login without starting a thread.
            checkEngine('sdk-codex', SDK_CODEX_KEY);
        }
    } catch (err) {
        sdkShowError(err.message);
    } finally {
        sdkSavingMode = false;
        renderSdkToolMode();
    }
}

function sdkShowError(message) {
    const error = document.getElementById('sdk-error');
    error.querySelector('span').textContent = message;
    error.classList.toggle('hidden', !message);
}

async function loadSdkView() {
    const seq = ++sdkLoadSeq;
    const status = document.getElementById('sdk-codex-engine-status');
    sdkShowError('');
    document.getElementById('sdk-tool-mode').disabled = true;
    status.textContent = t('board_loading');
    refreshSdkUsage();
    try {
        // The roster response also restores any ongoing silent check.
        const [roster] = await Promise.all([loadAgentCatalog(), loadEngineCatalog(true)]);
        if (seq !== sdkLoadSeq) return;
        if (!roster || !enginePreset('codex')) throw new Error(t('board_load_failed'));
        renderSdkToolMode();
        renderEngineStatus('sdk-codex', SDK_CODEX_KEY);
    } catch (err) {
        if (seq !== sdkLoadSeq) return;
        status.replaceChildren();
        sdkShowError(err.message);
    }
}

function sdkWindowLabel(minutes) {
    if (minutes === 10080) return t('sdk_weekly');
    if (!minutes) return t('sdk_quota');
    if (minutes % 60 === 0) return t('sdk_hours').replace('{n}', minutes / 60);
    return t('sdk_minutes').replace('{n}', minutes);
}

function renderSdkUsage(data) {
    const plan = document.getElementById('sdk-plan');
    const usage = document.getElementById('sdk-usage');
    plan.textContent = (data.plan || '').replace(/_/g, ' ').replace(/\b\w/g, ch => ch.toUpperCase());
    plan.classList.toggle('hidden', !data.plan);
    if (!data.windows?.length) {
        const key = {
            needs_login: 'sdk_login_required',
            unsupported: 'sdk_no_subscription',
            not_installed: 'sdk_cli_missing',
        }[data.status];
        usage.textContent = t(key || 'sdk_usage_unavailable');
        return;
    }
    const format = new Intl.DateTimeFormat(currentLang, {
        month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    });
    const meters = data.windows.map(windowInfo => {
        const label = sdkWindowLabel(windowInfo.minutes);
        const remaining = windowInfo.remaining;
        const date = new Date(windowInfo.resets_at * 1000);
        const reset = windowInfo.resets_at && Number.isFinite(date.getTime())
            ? t('sdk_resets').replace('{time}', format.format(date)) : '';
        const text = t('sdk_remaining').replace('{percent}', remaining);
        return `<div>
            <div class="flex items-center justify-between gap-2 text-sm text-slate-700 dark:text-slate-200">
                <span>${escapeHtml(label)}</span><strong class="tabular-nums">${escapeHtml(text)}</strong>
            </div>
            <meter class="sdk-meter" min="0" max="100" low="15" high="30" optimum="100"
                value="${remaining}" aria-label="${escapeHtml(label)}" aria-valuetext="${escapeHtml(text)}"></meter>
            ${escapeHtml(reset)}
        </div>`;
    });
    usage.innerHTML = `<div class="sdk-meters">${meters.join('')}</div>`;
}

async function refreshSdkUsage(force = false) {
    const button = document.getElementById('sdk-refresh');
    const usage = document.getElementById('sdk-usage');
    if (!force && button.disabled) return;
    const seq = ++sdkUsageSeq;
    // Cache only successful, redacted results in this page. Manual refresh always re-reads the CLI.
    if (!force && sdkUsageCache && Date.now() - sdkUsageCache.at < 60000) {
        renderSdkUsage(sdkUsageCache.data);
        return;
    }
    sdkUsageCache = null;
    button.disabled = true;
    usage.setAttribute('aria-busy', 'true');
    if (!usage.firstChild) usage.textContent = t('board_loading');
    try {
        const data = await engineApi({ action: 'codex_usage' }).then(waitEngineJob);
        if (seq !== sdkUsageSeq) return;
        renderSdkUsage(data);
        if (data.status === 'ready') sdkUsageCache = { data, at: Date.now() };
    } catch {
        if (seq === sdkUsageSeq) renderSdkUsage({ status: 'error' });
    } finally {
        if (seq === sdkUsageSeq) {
            button.disabled = false;
            usage.removeAttribute('aria-busy');
        }
    }
}
