import { Markdown } from "@/components/Markdown/Markdown";

import { useStream } from "../../stream";

interface Props {
  /** 停止时已经生成的正文 */
  base: string;
}

/**
 * 续写中的正文：只有这个叶子订阅流式状态，消息列表不跟着每个 token 重渲染。
 */
export function ContinuingMarkdown({ base }: Props) {
  const { text } = useStream();
  return <Markdown text={base + text} />;
}
