import type { WebMode } from "./types";

const WEB_MODE_KEY = "kb.chat.webMode";

/** 读取上次的联网偏好；隐私模式下 localStorage 会抛错，一律退回关闭 */
export function readStoredWebMode(): WebMode {
  try {
    // force 已不在界面上暴露，历史值统一收敛成 auto，避免开关显示开却跳过知识库
    const stored = localStorage.getItem(WEB_MODE_KEY);
    if (stored === "auto" || stored === "force") return "auto";
  } catch {
    return "off";
  }
  return "off";
}

export function storeWebMode(mode: WebMode): void {
  try {
    localStorage.setItem(WEB_MODE_KEY, mode);
  } catch {
    // 存不了只影响下次进来，不影响本次
  }
}
