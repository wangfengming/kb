import { useRef } from "react";

import { uploadFiles } from "../../store";
import styles from "./UploadZone.module.scss";

export function UploadZone() {
  const inputRef = useRef<HTMLInputElement>(null);

  function takeFiles(files: FileList | null): void {
    if (files?.length) uploadFiles(Array.from(files));
  }

  return (
    <div
      className={styles.root}
      onDragOver={(event) => event.preventDefault()}
      onDrop={(event) => {
        event.preventDefault();
        takeFiles(event.dataTransfer.files);
      }}
      onPaste={(event) => takeFiles(event.clipboardData.files)}
    >
      <button className={styles.button} onClick={() => inputRef.current?.click()}>
        上传文档
      </button>
      <span className={styles.hint}>拖拽或粘贴 PDF、Word、PPT、Excel、Markdown、TXT、CSV、HTML，解析在后台进行</span>
      <input
        ref={inputRef}
        type="file"
        multiple
        hidden
        accept=".pdf,.docx,.pptx,.xlsx,.xlsm,.md,.markdown,.txt,.csv,.html,.htm"
        onChange={(event) => {
          takeFiles(event.target.files);
          event.target.value = "";
        }}
      />
    </div>
  );
}
