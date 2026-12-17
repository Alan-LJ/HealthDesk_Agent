// Use local calendar boundaries. Storage is optional for a file opened directly.
function watchTheme(names, storageKey, render) {
  let sessionChoice = null;
  let timer;

  function interval(now) {
    const hour = now.getHours();
    const day = hour >= 7 && hour < 19;
    const start = new Date(now);
    if (hour < 7) start.setDate(start.getDate() - 1);
    start.setHours(day ? 7 : 19, 0, 0, 0);
    const end = new Date(now);
    if (hour >= 19) end.setDate(end.getDate() + 1);
    end.setHours(day ? 19 : 7, 0, 0, 0);
    return {slot: start.getTime(), fallback: day ? 'sage' : 'night', end};
  }

  function preference(slot) {
    if (sessionChoice && sessionChoice.slot !== slot) sessionChoice = null;
    try {
      const saved = sessionChoice || JSON.parse(localStorage.getItem(storageKey));
      if (saved?.slot === slot && typeof saved.theme === 'string' &&
          Object.hasOwn(names, saved.theme)) return saved.theme;
    } catch { /* Private browsing and some local files do not provide storage. */ }
    return null;
  }

  function select(theme) {
    const saved = {slot: interval(new Date()).slot, theme};
    try {
      if (theme) localStorage.setItem(storageKey, JSON.stringify(saved));
      else localStorage.removeItem(storageKey);
      sessionChoice = null;
    } catch {
      sessionChoice = saved;
    }
    sync();
  }

  function sync() {
    clearTimeout(timer);
    const now = new Date();
    const {slot, fallback, end} = interval(now);
    const choice = preference(slot);
    const active = choice || fallback;
    const boundary = fallback === 'sage' ? '19:00' : '07:00';
    render({active, choice, boundary});
    // Re-evaluate the wall clock after suspend, time-zone changes and timer throttling.
    timer = setTimeout(sync, Math.max(1, Math.min(60000, end - now)));
  }

  window.addEventListener('focus', sync);
  window.addEventListener('pageshow', sync);
  document.addEventListener('visibilitychange', sync);
  window.addEventListener('storage', e => {
    if (e.key === storageKey || e.key === null) sync();
  });
  sync();
  return {sync, select};
}
