import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import cx from "classnames";
import { PanelIcon } from "@/icons/PanelIcon";
import { PlusIcon } from "@/icons/PlusIcon";
import { SearchIcon } from "@/icons/SearchIcon";

import { ChatSidebar } from "./components/ConversationNav/ChatSidebar";
import { SearchDialog } from "./components/ConversationNav/SearchDialog";
import { ConversationBody } from "./components/Conversation/ConversationBody";
import { Composer } from "./components/Composer/Composer";
import { MessageList } from "./components/Conversation/MessageList";
import { useConversations } from "./conversations";
import {
  cancelEdit,
  continueAnswer,
  loadConversation,
  loadHealth,
  loadOlder,
  newConversation,
  onConversationCreated,
  regenerate,
  sendEdited,
  sendMessage,
  setWebMode,
  startEdit,
  stopStreaming,
  useChat,
} from "./store";
import { hasTextSelection } from "./utils";
import styles from "./Screen.module.scss";

const SIDEBAR_KEY = "kb.chat.sidebarOpen";
/** 「还没和任何地址同步过」的哨兵；用 undefined 会和「地址没有 id」撞车 */
const UNSYNCED = Symbol("unsynced");

/** 侧栏开合是纯 UI 偏好，放 localStorage；读不到就当展开 */
function readSidebarOpen(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_KEY) !== "0";
  } catch {
    return true;
  }
}

export function ChatScreen() {
  const { convId } = useParams<{ convId?: string }>();
  const navigate = useNavigate();
  const {
    messages,
    pending,
    error,
    webMode,
    isWebSearchAvailable,
    hasOlder,
    isLoadingOlder,
    isLoadingConversation,
    usage,
    editingId,
    continuingId,
  } = useChat();
  const { items: conversations } = useConversations();
  const [isSidebarOpen, setIsSidebarOpen] = useState(readSidebarOpen);
  const [isSearching, setIsSearching] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  /** 只有用户停在底部才跟随流式内容；往上翻去看历史时不抢滚动 */
  const followRef = useRef(true);
  /** 已经加载到内存里的会话 id；用来区分「地址变了要拉」和「刚创建、已在内存」 */
  const loadedConvRef = useRef<string | null | typeof UNSYNCED>(UNSYNCED);

  const conversationKey = convId ?? null;
  const handleRegenerate = useCallback(() => {
    void regenerate();
  }, []);
  const handleSend = useCallback((text: string) => {
    // 自己发消息一定是要看最新回答，重新进入跟随状态
    followRef.current = true;
    void sendMessage(text);
  }, []);
  const handleEdit = useCallback((messageId: string) => {
    startEdit(messageId);
  }, []);
  const handleContinue = useCallback((messageId: string) => {
    // 续写是在已有回答上继续长，用户一定想看最新内容
    followRef.current = true;
    void continueAnswer(messageId);
  }, []);
  const handleSubmitEdit = useCallback((text: string) => {
    followRef.current = true;
    void sendEdited(text);
  }, []);
  const isEmpty = messages.length === 0 && !pending && !isLoadingConversation;
  const canRetry = !pending && !isLoadingConversation && messages.at(-1)?.role === "user";
  // 页头与侧栏共用会话记录里的标题：改名后三处（侧栏、页头、搜索）一起变。
  // 刷新页面时列表还没回来就先用占位词，不拿首条提问现拼——那会把 markdown 源码露在页头
  const conversationTitle = conversations.find((item) => item.id === convId)?.title;

  useEffect(() => {
    void loadHealth();
  }, []);

  // 单向数据流：地址变 → 加载；地址没有 id → 就是新会话
  useEffect(() => {
    if (convId === loadedConvRef.current) return;
    loadedConvRef.current = convId ?? null;
    if (convId) {
      void loadConversation(convId);
    } else {
      newConversation();
    }
  }, [convId]);

  // 新会话创建后写回地址；此时内容已在内存里，标注为已加载，避免再拉一遍打断流式
  useEffect(
    () =>
      onConversationCreated((id) => {
        loadedConvRef.current = id;
        navigate(`/chat/${id}`, { replace: true });
      }),
    [navigate],
  );

  // 地址是路由事件；等会话加载结束后再落到底部，避免两个会话消息数相同导致漏滚。
  useEffect(() => {
    if (isLoadingConversation) return;
    const node = scrollRef.current;
    if (!node) return;
    followRef.current = true;
    node.scrollTop = node.scrollHeight;
  }, [convId, isLoadingConversation]);

  // 新消息落库后跟随到底；用户往上翻或正在选中文本时不打断
  useEffect(() => {
    const node = scrollRef.current;
    if (!node || !followRef.current || hasTextSelection()) return;
    node.scrollTop = node.scrollHeight;
  }, [messages.length]);

  function toggleSidebar(open: boolean): void {
    setIsSidebarOpen(open);
    try {
      localStorage.setItem(SIDEBAR_KEY, open ? "1" : "0");
    } catch {
      // 存不了只影响下次进来
    }
  }

  function startNew(): void {
    newConversation();
    navigate("/chat");
  }

  return (
    <section className={styles.root}>
      <ChatSidebar
        isOpen={isSidebarOpen}
        onNewChat={startNew}
        onCollapse={() => toggleSidebar(false)}
        onSearch={() => setIsSearching(true)}
      />

      <div className={styles.main}>
        <header className={styles.head}>
          <div
            className={cx(styles.toolbar, !isSidebarOpen && styles.toolbarVisible)}
            aria-hidden={isSidebarOpen}
            inert={isSidebarOpen}
          >
            <button className={styles.icon} aria-label="展开会话列表" onClick={() => toggleSidebar(true)}>
              <PanelIcon />
            </button>
            <button className={styles.icon} aria-label="搜索会话" onClick={() => setIsSearching(true)}>
              <SearchIcon />
            </button>
            <button className={styles.icon} aria-label="开启新对话" onClick={startNew}>
              <PlusIcon />
            </button>
          </div>
          <h1 className={styles.title}>{conversationTitle ?? "问答"}</h1>
        </header>

        <ConversationBody
          conversationId={conversationKey}
          messages={messages}
          scrollRef={scrollRef}
          followRef={followRef}
          isEmpty={isEmpty}
          messageList={(showSources) => (
            <MessageList
              messages={messages}
              onShowSources={showSources}
              scrollRef={scrollRef}
              followRef={followRef}
              hasOlder={hasOlder}
              isLoadingOlder={isLoadingOlder}
              onLoadOlder={() => void loadOlder()}
              onRegenerate={handleRegenerate}
              onContinue={handleContinue}
              continuingId={continuingId}
              onEdit={handleEdit}
              editingId={editingId}
              onSubmitEdit={handleSubmitEdit}
              onCancelEdit={cancelEdit}
              isPending={pending}
              isLoading={isLoadingConversation}
            />
          )}
          footer={
            <>
              {(error || canRetry) && (
                <div className={styles.feedback}>
                  {error && (
                    <span className={styles.error} role="alert">
                      {error}
                    </span>
                  )}
                  {canRetry && (
                    <button type="button" className={styles.retry} onClick={handleRegenerate}>
                      重试回答
                    </button>
                  )}
                </div>
              )}
              <Composer
                isPending={pending}
                isLoading={isLoadingConversation}
                isWebSearchAvailable={isWebSearchAvailable}
                webMode={webMode}
                usage={usage}
                onSend={handleSend}
                onStop={stopStreaming}
                onWebModeChange={setWebMode}
              />
            </>
          }
        />
      </div>

      {isSearching && <SearchDialog onClose={() => setIsSearching(false)} />}
    </section>
  );
}
