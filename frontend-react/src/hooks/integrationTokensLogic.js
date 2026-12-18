export function markTokenRevoked(tokens, tokenId) {
  if (!Array.isArray(tokens)) return tokens;
  return tokens.map((token) => (token.id === tokenId ? { ...token, status: "revoked" } : token));
}

export function createInitialIntegrationTokensState(enabled = false) {
  return {
    tokens: null,
    loading: Boolean(enabled),
    loadError: false,
    revokeTarget: null,
    revoking: false,
    revokeError: "",
    lastRevoked: null
  };
}

export function createIntegrationTokensController({
  fetchTokens,
  revokeToken,
  mapError,
  initialEnabled = false,
  onStateChange
}) {
  let state = createInitialIntegrationTokensState(initialEnabled);
  let enabled = false;
  let mounted = true;
  let sessionGen = 0;
  let loadGen = 0;

  function update(patch) {
    state = { ...state, ...patch };
    onStateChange?.(state);
  }

  function mount() {
    mounted = true;
  }

  function dispose() {
    mounted = false;
    enabled = false;
    sessionGen += 1;
    loadGen += 1;
  }

  async function load() {
    if (!mounted || !enabled) return false;
    const currentSession = sessionGen;
    const currentLoad = ++loadGen;
    update({ loading: true, loadError: false });
    try {
      const data = await fetchTokens();
      if (!mounted || !enabled || sessionGen !== currentSession || loadGen !== currentLoad) {
        return false;
      }
      update({
        tokens: data?.tokens || [],
        loading: false,
        loadError: false
      });
      return true;
    } catch {
      if (!mounted || !enabled || sessionGen !== currentSession || loadGen !== currentLoad) {
        return false;
      }
      update({
        loading: false,
        loadError: true
      });
      return false;
    }
  }

  function setEnabled(nextEnabled) {
    const normalized = Boolean(nextEnabled);
    if (normalized === enabled) return;
    enabled = normalized;
    if (!enabled) {
      sessionGen += 1;
      loadGen += 1;
      state = createInitialIntegrationTokensState(false);
      onStateChange?.(state);
      return;
    }
    load();
  }

  function openRevoke(token) {
    if (state.revoking) return;
    update({ revokeError: "", revokeTarget: token });
  }

  function closeRevoke() {
    if (state.revoking) return;
    update({ revokeTarget: null, revokeError: "" });
  }

  async function handleRevoke() {
    const target = state.revokeTarget;
    if (!target || state.revoking || !mounted || !enabled) return false;
    const currentSession = sessionGen;
    update({ revoking: true, revokeError: "" });
    try {
      await revokeToken(target.id);
      if (!mounted || !enabled || sessionGen !== currentSession) {
        return false;
      }
      update({
        tokens: markTokenRevoked(state.tokens, target.id),
        revokeTarget: null,
        revoking: false,
        revokeError: "",
        lastRevoked: {
          id: target.id,
          name: target.name,
          seq: (state.lastRevoked?.seq || 0) + 1
        }
      });
      await load();
      return true;
    } catch (error) {
      if (!mounted || !enabled || sessionGen !== currentSession) {
        return false;
      }
      update({
        revoking: false,
        revokeError: mapError(error)
      });
      return false;
    }
  }

  return {
    getState: () => state,
    mount,
    dispose,
    setEnabled,
    load,
    openRevoke,
    closeRevoke,
    handleRevoke
  };
}
