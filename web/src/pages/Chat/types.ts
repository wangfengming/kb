import type { ChatStep, ConversationUsage, Source } from "@/api/types";

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources?: Source[];
  route?: "kb" | "web" | "chat";
  degraded?: string | null;
  steps?: ChatStep[];
  /** 用户点「停止」后保留的半截回答 */
  stopped?: boolean;
  /** 消息时间（ISO）；本地乐观插入的消息取发送时刻 */
  createdAt?: string;
}

export type WebMode = "off" | "auto" | "force";

export interface ChatState {
  conversationId: string | null;
  messages: Message[];
  pending: boolean;
  error: string | null;
  webMode: WebMode;
  isWebSearchAvailable: boolean;
  hasOlder: boolean;
  isLoadingOlder: boolean;
  isLoadingConversation: boolean;
  /** 上下文水位与会话累计用量；新会话在首轮结束前为 null */
  usage: ConversationUsage | null;
  /** 正在就地编辑的提问 id；发送时改写这一条并丢掉其后的回答 */
  editingId: string | null;
  /** 正在续写的回答 id：正文长在这条消息上，不另起流式气泡 */
  continuingId: string | null;
}
