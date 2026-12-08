import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import type { Source } from "@/api/types";
import { cx } from "@/utils/cx";

import { ChatSidebar } from "./components/ChatSidebar";
import { Composer } from "./components/Composer";
import { MessageList } from "./components/MessageList";
import { SearchDialog } from "./components/SearchDialog";
import { SourcePanel } from "./components/SourcePanel";
import {
  loadConversation,
  loadHealth,
  loadOlder,
  newConversation,
  onConversationCreated,
  regenerate,
  sendMessage,
  setWebMode,
  stopStreaming,
  useChat,
} from "./store";
import styles from "./Screen.module.scss";

const SIDEBAR_KEY = "kb.chat.sidebarOpen";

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
    conversationId,
    hasOlder,
    isLoadingOlder,
    isLoadingConversation,
  } = useChat();
  const [sources, setSources] = useState<Source[] | null>(null);
  const [isSidebarOpen, setIsSidebarOpen] = useState(readSidebarOpen);
  const [isSearching, setIsSearching] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  /** 已经加载到内存里的会话 id；用来区分「地址变了要拉」和「刚创建、已在内存」 */
  const loadedConvRef = useRef<string | null | undefined>(undefined);

  const showSources = useCallback((next: Source[]) => setSources(next), []);
  const closeSources = useCallback(() => setSources(null), []);
  const handleRegenerate = useCallback(() => {
    void regenerate();
  }, []);
  const isEmpty = messages.length === 0 && !pending && !isLoadingConversation;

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

  // 切换会话后落到最新一条，和大多数聊天应用一致
  useEffect(() => {
    const node = scrollRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [conversationId, messages.length]);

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
            <button
              className={styles.icon}
              aria-label="展开会话列表"
              onClick={() => toggleSidebar(true)}
            >
              <PanelIcon />
            </button>
            <button className={styles.icon} aria-label="搜索会话" onClick={() => setIsSearching(true)}>
              <SearchIcon />
            </button>
            <button className={styles.icon} aria-label="开启新对话" onClick={startNew}>
              <ComposeIcon />
            </button>
          </div>
          <h1 className={styles.title}>{titleOf(messages)}</h1>
        </header>

        <div className={cx(styles.body, isEmpty && styles.emptyState)}>
          <div className={styles.column}>
            <MessageList
              messages={messages}
              onShowSources={showSources}
              scrollRef={scrollRef}
              hasOlder={hasOlder}
              isLoadingOlder={isLoadingOlder}
              onLoadOlder={() => void loadOlder()}
              onRegenerate={handleRegenerate}
              isPending={pending}
              isLoading={isLoadingConversation}
            />
            {error && (
              <p className={styles.error} role="alert">
                {error}
              </p>
            )}
            <Composer
              isPending={pending}
              isLoading={isLoadingConversation}
              isWebSearchAvailable={isWebSearchAvailable}
              webMode={webMode}
              onSend={(text) => void sendMessage(text)}
              onStop={stopStreaming}
              onWebModeChange={setWebMode}
            />
          </div>
          {sources && <SourcePanel sources={sources} onClose={closeSources} />}
        </div>
      </div>

      {isSearching && <SearchDialog onClose={() => setIsSearching(false)} />}
    </section>
  );
}

/** 标题取第一条用户消息，和侧栏、搜索保持一致 */
function titleOf(messages: { role: string; content: string }[]): string {
  const first = messages.find((item) => item.role === "user");
  if (!first) return "问答";
  return first.content.slice(0, 40);
}

function PanelIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
      <rect x="2" y="3" width="12" height="10" rx="2" />
      <path d="M6.2 3v10" />
    </svg>
  );
}

function SearchIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <circle cx="7" cy="7" r="4.6" />
      <path d="m10.6 10.6 3 3" strokeLinecap="round" />
    </svg>
  );
}

function ComposeIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
      <path d="M8 3.2v9.6M3.2 8h9.6" strokeLinecap="round" />
    </svg>
  );
}

