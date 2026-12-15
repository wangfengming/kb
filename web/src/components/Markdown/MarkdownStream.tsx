import { MarkdownBody } from "./MarkdownBody";
import { rootClass, type MarkdownVariant } from "./variant";

interface Props {
  /** 已闭合的块：props 不再变化，靠 MarkdownBody 的 memo 跳过热解析 */
  blocks: string[];
  /** 最后一块还在写，每批 token 都要重新解析 */
  pending?: string;
  variant?: MarkdownVariant;
}

/**
 * 流式正文。react-markdown 每次渲染都会重建 processor 并整段重解析，
 * 所以已写完的块各自渲染一次就固定下来，token 增长只影响 pending 这一块。
 *
 * 块之间不能共享定义，所以切块只按空行切：遇到引用式链接或脚注定义时整段不切
 * （见 `splitStream`），静态渲染仍走 `Markdown`。
 */
export function MarkdownStream({ blocks, pending, variant = "chat" }: Props) {
  return (
    <div className={rootClass(variant)}>
      {blocks.map((text, index) => (
        // 身份是「位置 + 正文」：同一位置被换成别的正文时整块重挂，而不是在原 DOM 上改字，
        // 用户停在这块里的选区就不会指向改过之后的别的字。
        <MarkdownBody key={`${index}:${text}`} text={text} variant={variant} />
      ))}
      {/* 尾部每批 token 都在变，key 必须保持不变，否则每 40ms 重建一次 DOM */}
      {pending ? <MarkdownBody key="pending" text={pending} variant={variant} /> : null}
    </div>
  );
}
