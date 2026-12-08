export interface Emitter {
  /** 通知全部订阅者 */
  emit(): void;
  /** 订阅变化；返回值即退订 */
  subscribe(listener: () => void): () => void;
  /** 订阅者数：惰性定时器靠它判断"还有没有人在看" */
  readonly size: number;
}

export function createEmitter(): Emitter {
  const listeners = new Set<() => void>();
  return {
    emit() {
      for (const listener of listeners) listener();
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    get size() {
      return listeners.size;
    },
  };
}

