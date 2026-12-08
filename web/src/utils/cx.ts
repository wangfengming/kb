/** 拼接 className，过滤假值；避免到处都是三元表达式 */
export function cx(...names: Array<string | false | null | undefined>): string {
  return names.filter(Boolean).join(" ");
}

