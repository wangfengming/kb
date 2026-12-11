import { Navigate, Route, Routes } from "react-router-dom";

import { AppNav } from "@/AppNav";
import { DialogHost } from "@/components/Dialog";
import { ChatScreen } from "@/pages/Chat/Screen";
import { DocumentDetailScreen } from "@/pages/Documents/Detail";
import { DocumentsScreen } from "@/pages/Documents/Screen";
import { MemoriesScreen } from "@/pages/Memories/Screen";
import { SearchScreen } from "@/pages/Search/Screen";

import styles from "./App.module.scss";

export default function App() {
  return (
    <div className={styles.root}>
      <AppNav />
      <main className={styles.main}>
        <Routes>
          <Route path="/chat" element={<ChatScreen />} />
          <Route path="/chat/:convId" element={<ChatScreen />} />
          {/* 会话列表已并入问答页侧栏，旧链接直接跳到问答 */}
          <Route path="/conversations" element={<Navigate to="/chat" replace />} />
          <Route path="/documents" element={<DocumentsScreen />} />
          <Route path="/documents/:docId" element={<DocumentDetailScreen />} />
          <Route path="/search" element={<SearchScreen />} />
          <Route path="/memories" element={<MemoriesScreen />} />
          <Route path="*" element={<Navigate to="/chat" replace />} />
        </Routes>
      </main>
      <DialogHost />
    </div>
  );
}
