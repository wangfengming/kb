import { useSyncExternalStore } from "react";

import { createEmitter } from "@/utils/emitter";

export interface DialogOptions {
  title: string;
  description?: string;
  confirmText?: string;
  cancelText?: string;
  danger?: boolean;
}

export interface DialogRequest extends DialogOptions {
  id: number;
}

let current: DialogRequest | null = null;
let resolveCurrent: ((confirmed: boolean) => void) | null = null;
let seq = 0;
const changes = createEmitter();

const read = () => current;

/** 命令式确认弹窗：await showDialog(...) 得到 true / false */
export function showDialog(options: DialogOptions): Promise<boolean> {
  // 上一个还挂着就按取消处理，避免 Promise 永久未决
  resolveCurrent?.(false);
  return new Promise<boolean>((resolve) => {
    current = { ...options, id: ++seq };
    resolveCurrent = resolve;
    changes.emit();
  });
}

export function useDialogRequest(): DialogRequest | null {
  return useSyncExternalStore(changes.subscribe, read);
}

export function settleDialog(confirmed: boolean): void {
  const resolve = resolveCurrent;
  current = null;
  resolveCurrent = null;
  changes.emit();
  resolve?.(confirmed);
}

