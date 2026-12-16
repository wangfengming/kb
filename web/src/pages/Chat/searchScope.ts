/** 会话搜索范围是纯 UI 偏好：跟着人走，不跟着会话走 */

import type { SearchScope } from "@/api/types";

const SEARCH_SCOPE_KEY = "kb.chat.searchScope";

/** 读取上次选的范围；隐私模式下 localStorage 会抛错，一律退回仅标题 */
export function readSearchScope(): SearchScope {
  try {
    if (localStorage.getItem(SEARCH_SCOPE_KEY) === "title_and_content") return "title_and_content";
  } catch {
    return "title";
  }
  return "title";
}

export function storeSearchScope(scope: SearchScope): void {
  try {
    localStorage.setItem(SEARCH_SCOPE_KEY, scope);
  } catch {
    // 存不了只影响下次进来，不影响本次
  }
}
