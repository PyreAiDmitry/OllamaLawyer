import React, { useRef, useState } from "react";
import { Globe, Upload, Video } from "lucide-react";

interface Props {
  onUploadFiles: (files: File[]) => Promise<void>;
  onAddUrl?: (url: string) => Promise<void>;
  onAddVideoUrl?: (url: string) => Promise<void>;
  compact?: boolean;
  offlineMode?: boolean;
}

const ACCEPT_ATTR =
  ".pdf,.doc,.docx,.md,.txt,.csv,.odt,.rtf,.xls,.xlsx,.ppt,.pptx,.jpg,.jpeg,.png,.webp,.mp3,.ogg,.aac,.mp4,.mov,.html,.htm";

export const FileUploader: React.FC<Props> = ({
  onUploadFiles,
  onAddUrl,
  onAddVideoUrl,
  compact = false,
  offlineMode = false,
}) => {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [webUrl, setWebUrl] = useState("");
  const [vidUrl, setVidUrl] = useState("");
  const [error, setError] = useState<string | null>(null);

  const handleFiles = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    setError(null);
    setBusy(true);
    try {
      await onUploadFiles(Array.from(fileList));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  };

  const handleUrl = async (kind: "web" | "video") => {
    const val = (kind === "web" ? webUrl : vidUrl).trim();
    if (!val) return;
    setError(null);
    setBusy(true);
    try {
      if (kind === "web" && onAddUrl) {
        await onAddUrl(val);
        setWebUrl("");
      } else if (kind === "video" && onAddVideoUrl) {
        await onAddVideoUrl(val);
        setVidUrl("");
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div
        className={`dropzone${dragging ? " dragging" : ""}`}
        style={compact ? { padding: 11 } : undefined}
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          void handleFiles(e.dataTransfer.files);
        }}
      >
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={ACCEPT_ATTR}
          style={{ display: "none" }}
          onChange={(e) => void handleFiles(e.target.files)}
        />
        <div style={{ display: "flex", alignItems: "center", justifyContent: "center", gap: 8, fontWeight: 600 }}>
          <Upload size={16} />
          <span>{busy ? "Загружаю…" : "Перетащите файлы или нажмите для выбора"}</span>
        </div>
        {!compact && (
          <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 4 }}>
            PDF, DOC/DOCX, ODT, RTF, MD/TXT/CSV, XLS/XLSX, PPT/PPTX, JPEG/PNG/WEBP, MP3/OGG/AAC, MP4/MOV, HTML
          </div>
        )}
      </div>

      {(onAddUrl || onAddVideoUrl) && (
        <div className="grid-2">
          {onAddUrl && (
            <div style={{ display: "flex", gap: 6 }}>
              <input
                type="url"
                className="input"
                placeholder={offlineMode ? "URL недоступен (офлайн)" : "Ссылка на веб-страницу (HTML)…"}
                value={webUrl}
                disabled={offlineMode || busy}
                onChange={(e) => setWebUrl(e.target.value)}
              />
              <button
                type="button"
                className="btn btn-sm"
                disabled={offlineMode || busy || !webUrl.trim()}
                onClick={() => void handleUrl("web")}
                title="Добавить веб-страницу"
              >
                <Globe size={14} /> URL
              </button>
            </div>
          )}
          {onAddVideoUrl && (
            <div style={{ display: "flex", gap: 6 }}>
              <input
                type="url"
                className="input"
                placeholder={offlineMode ? "Видео-ссылка недоступна (офлайн)" : "Ссылка на видео (YouTube / RuTube / VK)…"}
                value={vidUrl}
                disabled={offlineMode || busy}
                onChange={(e) => setVidUrl(e.target.value)}
              />
              <button
                type="button"
                className="btn btn-sm"
                disabled={offlineMode || busy || !vidUrl.trim()}
                onClick={() => void handleUrl("video")}
                title="Добавить ссылку на видео"
              >
                <Video size={14} /> Видео
              </button>
            </div>
          )}
        </div>
      )}

      {error && <div className="alert-banner alert-danger">{error}</div>}
    </div>
  );
};
