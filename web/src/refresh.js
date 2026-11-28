export function singleFlight(action) {
  let pending = null;
  return () => {
    if (!pending)
      pending = Promise.resolve()
        .then(action)
        .finally(() => {
          pending = null;
        });
    return pending;
  };
}

export function pollAfterCompletion(action, delay, onError) {
  let stopped = false;
  let timer;
  const tick = async () => {
    try {
      await action();
    } catch (error) {
      if (!stopped) onError(error);
    } finally {
      if (!stopped) timer = setTimeout(tick, delay);
    }
  };
  timer = setTimeout(tick, delay);
  return () => {
    stopped = true;
    clearTimeout(timer);
  };
}
