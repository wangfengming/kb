import { useMemo } from "react";

import { MarkdownStream } from "@/components/Markdown/MarkdownStream";
import { splitStream } from "@/utils/streamMarkdown";

import { useStream } from "../../stream";

interface Props {
  /** 停止时已经生成的正文 */
  base: string;
}

/**
 * 续写中的正文：只有这个叶子订阅流式状态，消息列表不跟着每个 token 重渲染。
 * 拼接后按空行切块，已经写完的段落不再跟着每个 token 重解析。
 */
export function ContinuingMarkdown({ base }: Props) {
  const { text } = useStream();
  const { blocks, rest } = useMemo(() => splitStream(base + text), [base, text]);
  return <MarkdownStream blocks={blocks} pending={rest} />;
}
