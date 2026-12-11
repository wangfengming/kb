export interface Emitter<T = void> {
  /** 通知全部订阅者，可携带载荷 */
  emit(payload: T): void;

  /** 订阅变化；返回值即退订 */
  subscribe(listener: (payload: T) => void): () => void;

  /** 订阅者数：惰性定时器靠它判断"还有没有人在看" */
  readonly size: number;
}

/**
 * 全项目唯一的发布订阅件。
 *
 * 默认 T = void，即"只通知不传值"；需要带数据时显式声明载荷类型，
 * 不要在模块里另开一个 Set 存 lastValue 绕过它。
 */
export function createEmitter<T = void>(): Emitter<T> {
  const listeners = new Set<(payload: T) => void>();
  return {
    emit(payload: T) {
      for (const listener of listeners) listener(payload);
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
