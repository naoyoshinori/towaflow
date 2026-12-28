// Pure async concurrency primitives (generation guards and single-flight locks).

/**
 * Latest-only generation guard for async loaders.
 * Each `next()` invalidates all earlier tokens so out-of-order responses can be dropped.
 */
export function createLatestGuard() {
  let seq = 0;
  return {
    next() { return ++seq; },
    isCurrent(token) { return token === seq; },
    invalidate() { seq += 1; },
  };
}

/**
 * Single-flight lock that ignores re-entrant calls while an async task is in flight
 * and notifies `onChange(busy)` on enter/exit via `try/finally`.
 *
 * @param {((busy: boolean) => void) | null} [onChange]
 */
export function createSingleFlight(onChange = null) {
  let active = false;
  return {
    get busy() { return active; },
    /**
     * @template T
     * @param {() => Promise<T>} fn
     * @returns {Promise<T | undefined>}
     */
    async run(fn) {
      if (active) return undefined;
      active = true;
      onChange?.(true);
      try {
        return await fn();
      } finally {
        active = false;
        onChange?.(false);
      }
    },
  };
}
