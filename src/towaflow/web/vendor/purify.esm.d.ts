declare const DOMPurify: {
  addHook(hook: string, cb: (node: Element) => void): void;
  sanitize(dirty: string, cfg?: Record<string, any>): DocumentFragment;
};
export default DOMPurify;
