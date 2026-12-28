const SDK_CODEX_KEY = 'sdk:codex'; // ':' cannot occur in a roster id.
let sdkLoadSeq = 0;

function sdkShowError(message) {
    const error = document.getElementById('sdk-error');
    error.querySelector('span').textContent = message;
    error.classList.toggle('hidden', !message);
}

async function loadSdkView() {
    const seq = ++sdkLoadSeq;
    const status = document.getElementById('sdk-codex-engine-status');
    sdkShowError('');
    status.textContent = t('board_loading');
    try {
        // The roster response also restores any ongoing silent check.
        const [roster] = await Promise.all([loadAgentCatalog(), loadEngineCatalog(true)]);
        if (seq !== sdkLoadSeq) return;
        if (!roster || !enginePreset('codex')) throw new Error(t('board_load_failed'));
        renderEngineStatus('sdk-codex', SDK_CODEX_KEY);
    } catch (err) {
        if (seq !== sdkLoadSeq) return;
        status.replaceChildren();
        sdkShowError(err.message);
    }
}
