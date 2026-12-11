import React, { useEffect, useState } from "react";
import { Download, RefreshCw, Shield, Wifi } from "lucide-react";
import { api, streamSSE } from "../api/client";
import type { AppSettingsPayload, ModelsStatusPayload } from "../types";

interface Props {
  settingsPayload: AppSettingsPayload | null;
  modelsStatus: ModelsStatusPayload | null;
  onRefresh: () => Promise<void>;
}

export const SettingsPage: React.FC<Props> = ({ settingsPayload, modelsStatus, onRefresh }) => {
  const [form, setForm] = useState(settingsPayload?.settings || null);
  const [saving, setSaving] = useState(false);
  const [restartNeeded, setRestartNeeded] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [pullModelName, setPullModelName] = useState("");
  const [pullProgress, setPullProgress] = useState<string | null>(null);
  const [pulling, setPulling] = useState(false);

  // 3-state color scheme preference in Settings (Modern Web Guidance)
  const [themePref, setThemePref] = useState<"system" | "light" | "dark">(() => {
    try {
      const saved = localStorage.getItem("color-scheme");
      if (saved === "light" || saved === "dark") return saved;
    } catch {
      // ignore
    }
    return "system";
  });

  useEffect(() => {
    if (settingsPayload?.settings) setForm(settingsPayload.settings);
  }, [settingsPayload]);

  const applyTheme = (mode: "system" | "light" | "dark") => {
    setThemePref(mode);
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (mode === "system") {
      try {
        localStorage.removeItem("color-scheme");
      } catch {
        // ignore
      }
      if (meta) meta.setAttribute("content", "light dark");
    } else {
      try {
        localStorage.setItem("color-scheme", mode);
      } catch {
        // ignore
      }
      if (meta) meta.setAttribute("content", mode);
    }
  };

  if (!form || !settingsPayload) {
    return <div className="surface-card">Загрузка настроек…</div>;
  }

  const handleSave = async () => {
    setSaving(true);
    setNotice(null);
    try {
      const res = await api.patchSettings(form);
      setRestartNeeded(res.restart_required);
      setNotice("Настройки сохранены.");
      await onRefresh();
    } catch (e) {
      setNotice(`Ошибка сохранения: ${(e as Error).message}`);
    } finally {
      setSaving(false);
    }
  };

  const handlePull = async (name: string) => {
    const clean = name.trim();
    if (!clean) return;
    setPulling(true);
    setPullProgress(`Загрузка ${clean}…`);
    await streamSSE(
      "/api/models/pull",
      { model: clean },
      {
        onEvent: (ev, data) => {
          if (ev === "progress") {
            const pct =
              data.total && data.completed
                ? ` (${Math.round((Number(data.completed) / Number(data.total)) * 100)}%)`
                : "";
            setPullProgress(`${String(data.status || "Загрузка")}${pct}`);
          } else if (ev === "done") {
            setPullProgress(`Модель ${clean} успешно загружена!`);
          } else if (ev === "error") {
            setPullProgress(`Ошибка: ${String(data.message)}`);
          }
        },
        onError: (err) => setPullProgress(`Ошибка: ${err}`),
      }
    );
    setPulling(false);
    await onRefresh();
  };

  const presets = Object.values(settingsPayload.presets);
  const installed = modelsStatus?.installed || [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="surface-card">
        <h1 style={{ fontSize: 20 }}>Настройки OllamaLawyer (32 ГБ ОЗУ • RTX 2060 Super 8 ГБ)</h1>
        <p style={{ margin: "4px 0 14px", color: "var(--text-secondary)", fontSize: 13 }}>
          Эмбеддинги ({form.embedding_model}), OCR и Whisper по умолчанию работают в 32 ГБ ОЗУ на CPU, оставляя все 8 ГБ видеопамяти для языковой модели.
        </p>

        {notice && <div className="alert-banner alert-ok" style={{ marginBottom: 12 }}>{notice}</div>}
        {restartNeeded && (
          <div className="alert-banner alert-warn" style={{ marginBottom: 12, justifyContent: "space-between", alignItems: "center" }}>
            <span>Изменён режим локальной сети (LAN). Перезапустите сервер, чтобы применить биндинг.</span>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={async () => {
                const res = await api.restartServer();
                setNotice(res.restarting ? "Перезапуск сервера…" : res.message || "Перезапустите start.bat");
              }}
            >
              Перезапустить сервер
            </button>
          </div>
        )}

        <div className="grid-2">
          <div className="field-group">
            <label className="field-label">Пресет под ваше железо</label>
            <select
              className="select"
              value={form.active_preset}
              onChange={(e) => {
                const pid = e.target.value;
                const p = settingsPayload.presets[pid];
                setForm({
                  ...form,
                  active_preset: pid,
                  default_model: p ? p.model : form.default_model,
                  default_num_ctx: p ? p.num_ctx : form.default_num_ctx,
                });
              }}
            >
              {presets.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
          </div>

          <div className="field-group">
            <label className="field-label">Активная модель Ollama (или hf.co/…)</label>
            <input
              className="input"
              value={form.default_model}
              onChange={(e) => setForm({ ...form, default_model: e.target.value })}
            />
          </div>

          <div className="field-group">
            <label className="field-label">Модель эмбеддингов (CPU RAM, num_gpu=0)</label>
            <input
              className="input"
              value={form.embedding_model}
              onChange={(e) => setForm({ ...form, embedding_model: e.target.value })}
            />
          </div>

          <div className="field-group">
            <label className="field-label">Vision-модель для баннеров (выгружается после шага)</label>
            <input
              className="input"
              value={form.vision_model}
              onChange={(e) => setForm({ ...form, vision_model: e.target.value })}
            />
          </div>

          <div className="field-group">
            <label className="field-label">Контекст (num_ctx)</label>
            <input
              type="number"
              className="input"
              value={form.default_num_ctx}
              onChange={(e) => setForm({ ...form, default_num_ctx: Number(e.target.value) || 8192 })}
            />
          </div>

          <div className="field-group">
            <label className="field-label">Whisper (аудио/видео транскрибация)</label>
            <div style={{ display: "flex", gap: 8 }}>
              <select
                className="select"
                value={form.whisper_model}
                onChange={(e) => setForm({ ...form, whisper_model: e.target.value })}
              >
                <option value="base">base (быстрее)</option>
                <option value="small">small (баланс, реком.)</option>
                <option value="medium">medium (точнее)</option>
              </select>
              <select
                className="select"
                value={form.whisper_device}
                onChange={(e) => setForm({ ...form, whisper_device: e.target.value })}
              >
                <option value="cpu">CPU int8</option>
                <option value="cuda">CUDA (с откатом)</option>
              </select>
            </div>
          </div>

          <div className="field-group">
            <label className="field-label">Адрес Ollama</label>
            <input
              className="input"
              value={form.ollama_url}
              onChange={(e) => setForm({ ...form, ollama_url: e.target.value })}
            />
          </div>

          <div className="field-group">
            <label className="field-label">Опциональный SearXNG URL (резервный поиск)</label>
            <input
              className="input"
              placeholder="http://127.0.0.1:8888 (необязательно)"
              value={form.searxng_url}
              onChange={(e) => setForm({ ...form, searxng_url: e.target.value })}
            />
          </div>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 14 }}>
          <label style={{ display: "inline-flex", alignItems: "flex-start", gap: 8 }}>
            <input
              type="checkbox"
              style={{ marginTop: 3, flexShrink: 0 }}
              checked={form.offline_mode}
              onChange={(e) => setForm({ ...form, offline_mode: e.target.checked })}
            />
            <Shield size={15} style={{ marginTop: 2, flexShrink: 0 }} />
            <span>
              <strong>Режим «Только офлайн»</strong> — жёстко блокирует весь исходящий сетевой трафик (поиск, URL, видео, pull моделей).
            </span>
          </label>

          <label style={{ display: "inline-flex", alignItems: "flex-start", gap: 8 }}>
            <input
              type="checkbox"
              style={{ marginTop: 3, flexShrink: 0 }}
              checked={form.lan_enabled}
              onChange={(e) => setForm({ ...form, lan_enabled: e.target.checked })}
            />
            <Wifi size={15} style={{ marginTop: 2, flexShrink: 0 }} />
            <span>
              <strong>Совместный доступ в локальной сети (LAN)</strong> — открывает только ссылки <code>/shared/&lt;token&gt;</code>; ваш основной интерфейс остаётся строго на <code>127.0.0.1</code>.
            </span>
          </label>
        </div>

        <div style={{ marginTop: 16, display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span className="field-label">Тема интерфейса:</span>
            <div className="tabs-bar">
              {(["system", "light", "dark"] as const).map((t) => (
                <button
                  key={t}
                  type="button"
                  className={`tab-btn${themePref === t ? " active" : ""}`}
                  onClick={() => applyTheme(t)}
                >
                  {t === "system" ? "Системная" : t === "light" ? "Светлая" : "Тёмная"}
                </button>
              ))}
            </div>
          </div>

          <button type="button" className="btn btn-primary" disabled={saving} onClick={() => void handleSave()}>
            {saving ? "Сохраняю…" : "Сохранить настройки"}
          </button>
        </div>
      </div>

      {/* Vector reindex banner */}
      {settingsPayload.reindex_required && (
        <div className="alert-banner alert-warn" style={{ justifyContent: "space-between", alignItems: "center" }}>
          <span>
            Обнаружено {settingsPayload.mismatched_chunks} фрагментов без векторов для модели <code>{form.embedding_model}</code> (сейчас работает поиск FTS5).
          </span>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={settingsPayload.is_reindexing}
            onClick={async () => {
              await api.triggerReindex();
              setNotice("Фоновая переиндексация векторов запущена.");
              await onRefresh();
            }}
          >
            <RefreshCw size={13} /> Переиндексировать векторы
          </button>
        </div>
      )}

      {/* Ollama models management */}
      <div className="surface-card">
        <h2 style={{ fontSize: 16, marginBottom: 8 }}>Модели Ollama</h2>
        <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
          <input
            className="input"
            placeholder="Имя модели для скачивания (например: qwen2.5:7b, bge-m3, fableforge-ai/nexus-legal:q4_k_m, hf.co/DICPlay/RusMind-Znanie)"
            value={pullModelName}
            disabled={form.offline_mode || pulling}
            onChange={(e) => setPullModelName(e.target.value)}
          />
          <button
            type="button"
            className="btn btn-primary"
            disabled={form.offline_mode || pulling || !pullModelName.trim()}
            onClick={() => void handlePull(pullModelName)}
          >
            <Download size={14} /> Скачать
          </button>
        </div>

        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 12 }}>
          {["qwen2.5:7b", "bge-m3", "fableforge-ai/nexus-legal:q4_k_m", "hf.co/DICPlay/RusMind-Znanie", "gemma3:4b"].map((m) => (
            <button
              key={m}
              type="button"
              className="btn btn-sm"
              disabled={form.offline_mode || pulling}
              onClick={() => void handlePull(m)}
            >
              + {m}
            </button>
          ))}
        </div>

        {pullProgress && <div className="alert-banner alert-ok" style={{ marginBottom: 12 }}>{pullProgress}</div>}

        <div className="field-label" style={{ marginBottom: 6 }}>
          Установлено локально в Ollama ({installed.length}):
        </div>
        {installed.length === 0 ? (
          <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
            {modelsStatus?.health.reachable ? "Список установленных моделей пуст." : modelsStatus?.health.error}
          </div>
        ) : (
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {installed.map((m) => (
              <span key={m.name} className="badge badge-muted">
                {m.name}
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
