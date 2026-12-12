import React, { useEffect, useState } from "react";
import { CheckCircle2, Download, Eye, PlugZap, RefreshCw, Shield, Wifi, XCircle } from "lucide-react";
import { api, streamSSE } from "../api/client";
import type { AppSettingsPayload, ModelsStatusPayload, OllamaModelInfo, TestOllamaResult } from "../types";

interface Props {
  settingsPayload: AppSettingsPayload | null;
  modelsStatus: ModelsStatusPayload | null;
  onRefresh: () => Promise<void>;
}

function isLikelyVisionModel(m: OllamaModelInfo): boolean {
  if (m.capabilities?.includes("vision")) return true;
  const lower = m.name.toLowerCase();
  return (
    lower.includes("vision") ||
    lower.includes("-vl") ||
    lower.includes("llava") ||
    lower.includes("gemma3") ||
    lower.includes("qwen3.5") ||
    lower.includes("qwen3.8")
  );
}

export const SettingsPage: React.FC<Props> = ({ settingsPayload, modelsStatus, onRefresh }) => {
  const [form, setForm] = useState(settingsPayload?.settings || null);
  const [saving, setSaving] = useState(false);
  const [testingUrl, setTestingUrl] = useState(false);
  const [applyingUrl, setApplyingUrl] = useState(false);
  const [urlTestResult, setUrlTestResult] = useState<TestOllamaResult | null>(null);
  const [urlError, setUrlError] = useState<string | null>(null);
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

  const handleTestOllamaUrl = async () => {
    const raw = form.ollama_url.trim();
    if (!raw) {
      setUrlError("Укажите URL сервера Ollama (например: http://127.0.0.1:11434 или https://...trycloudflare.com).");
      return;
    }
    setTestingUrl(true);
    setUrlError(null);
    setUrlTestResult(null);
    try {
      const res = await api.testOllama(raw);
      setUrlTestResult(res);
      if (res.ollama_url && res.ollama_url !== form.ollama_url) {
        setForm((prev) => (prev ? { ...prev, ollama_url: res.ollama_url } : prev));
      }
    } catch (e) {
      setUrlError((e as Error).message);
    } finally {
      setTestingUrl(false);
    }
  };

  const handleApplyOllamaUrl = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const raw = form.ollama_url.trim();
    if (!raw) {
      setUrlError("Укажите URL сервера Ollama.");
      return;
    }
    setApplyingUrl(true);
    setUrlError(null);
    setNotice(null);
    try {
      const res = await api.patchSettings({ ollama_url: raw });
      setForm((prev) => (prev ? { ...prev, ollama_url: res.settings.ollama_url } : prev));
      setNotice(`Подключение Ollama переключено на ${res.settings.ollama_url} без перезапуска.`);
      await onRefresh();
    } catch (err) {
      setUrlError((err as Error).message);
    } finally {
      setApplyingUrl(false);
    }
  };

  const handleSelectModel = async (modelName: string, field: "default_model" | "vision_model" = "default_model") => {
    setSaving(true);
    setNotice(null);
    try {
      const res = await api.patchSettings({ [field]: modelName });
      setForm((prev) => (prev ? { ...prev, [field]: res.settings[field] } : prev));
      setNotice(
        field === "vision_model"
          ? `Vision-модель переключена на ${modelName}.`
          : `Активная модель переключена на ${modelName}.`
      );
      await onRefresh();
    } catch (e) {
      setNotice(`Ошибка выбора модели: ${(e as Error).message}`);
    } finally {
      setSaving(false);
    }
  };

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
  const installedNames = new Set(installed.map((m) => m.name));
  const activeUrl = modelsStatus?.ollama_url || modelsStatus?.health.url || settingsPayload.settings.ollama_url;
  const activeModelMissing =
    Boolean(modelsStatus?.health.reachable) && installed.length > 0 && !installedNames.has(form.default_model);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {/* Dedicated Ollama server URL connection card */}
      <div className="surface-card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h1 id="ollama-conn-heading" style={{ fontSize: 19, margin: 0 }}>
              Подключение к серверу Ollama (локальный или удалённый URL)
            </h1>
            <p style={{ margin: "4px 0 0", color: "var(--text-secondary)", fontSize: 13 }}>
              Укажите локальный адрес (<code>http://127.0.0.1:11434</code>) или URL удалённого сервера / туннеля (например, <code>https://…trycloudflare.com</code>).
            </p>
          </div>
          <span className={`badge ${modelsStatus?.health.reachable ? "badge-ok" : "badge-err"}`}>
            {modelsStatus?.health.reachable
              ? `Подключено • v${modelsStatus.health.version || "ok"} (${installed.length} мод.)`
              : "Нет связи"}
          </span>
        </div>

        <form
          aria-labelledby="ollama-conn-heading"
          onSubmit={(e) => void handleApplyOllamaUrl(e)}
          style={{ marginTop: 12, display: "flex", flexDirection: "column", gap: 10 }}
        >
          <div className="field-group" style={{ marginBottom: 0 }}>
            <label htmlFor="ollama-url-input" className="field-label">
              URL сервера Ollama
            </label>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <input
                id="ollama-url-input"
                name="ollama_url"
                type="url"
                inputMode="url"
                autoComplete="url"
                autoCorrect="off"
                autoCapitalize="none"
                spellCheck={false}
                required
                aria-invalid={urlError ? "true" : undefined}
                aria-describedby="ollama-url-help"
                className="input"
                style={{ flex: "1 1 280px" }}
                placeholder="http://127.0.0.1:11434 или https://your-host.trycloudflare.com"
                value={form.ollama_url}
                onChange={(e) => {
                  setForm({ ...form, ollama_url: e.target.value });
                  if (urlError) setUrlError(null);
                }}
              />
              <button
                type="button"
                className="btn"
                disabled={testingUrl || applyingUrl}
                onClick={() => void handleTestOllamaUrl()}
              >
                <PlugZap size={14} /> {testingUrl ? "Проверяю…" : "Проверить подключение"}
              </button>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={applyingUrl || testingUrl}
              >
                {applyingUrl ? "Применяю…" : "Применить URL"}
              </button>
              {form.ollama_url !== "http://127.0.0.1:11434" && (
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => {
                    setForm({ ...form, ollama_url: "http://127.0.0.1:11434" });
                    setUrlError(null);
                  }}
                >
                  Локальный (127.0.0.1:11434)
                </button>
              )}
            </div>
            <div id="ollama-url-help" style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 4 }}>
              Текущий активный сервер: <code>{activeUrl}</code>. Можно также запускать через <code>--ollama-url &lt;URL&gt;</code> или переменную <code>OLLAMA_LAWYER_OLLAMA_URL</code>.
            </div>
          </div>

          {urlError && (
            <div role="alert" className="alert-banner alert-err">
              <XCircle size={15} style={{ flexShrink: 0 }} />
              <span>{urlError}</span>
            </div>
          )}

          {urlTestResult && (
            <div
              role="status"
              aria-live="polite"
              className={`alert-banner ${urlTestResult.reachable ? "alert-ok" : "alert-err"}`}
            >
              {urlTestResult.reachable ? (
                <CheckCircle2 size={15} style={{ flexShrink: 0 }} />
              ) : (
                <XCircle size={15} style={{ flexShrink: 0 }} />
              )}
              <span>
                {urlTestResult.reachable
                  ? `Подключение успешно: Ollama v${urlTestResult.version || "ok"} (${urlTestResult.latency_ms} мс) — найдено моделей: ${urlTestResult.installed.length}.`
                  : urlTestResult.error || `Не удалось подключиться к ${urlTestResult.ollama_url}`}
              </span>
            </div>
          )}
        </form>
      </div>

      <div className="surface-card">
        <h2 style={{ fontSize: 18, margin: 0 }}>Настройки OllamaLawyer (32 ГБ ОЗУ • RTX 2060 Super 8 ГБ)</h2>
        <p style={{ margin: "4px 0 14px", color: "var(--text-secondary)", fontSize: 13 }}>
          Эмбеддинги ({form.embedding_model}), OCR и Whisper по умолчанию работают в 32 ГБ ОЗУ на CPU, оставляя все 8 ГБ видеопамяти для языковой модели.
        </p>

        {notice && (
          <div
            role={notice.startsWith("Ошибка") ? "alert" : "status"}
            aria-live="polite"
            className={`alert-banner ${notice.startsWith("Ошибка") ? "alert-err" : "alert-ok"}`}
            style={{ marginBottom: 12 }}
          >
            {notice}
          </div>
        )}
        {activeModelMissing && (
          <div className="alert-banner alert-warn" style={{ marginBottom: 12 }}>
            Активная модель <code>{form.default_model}</code> отсутствует на текущем сервере Ollama — нажмите на одну из доступных моделей ниже, чтобы переключиться в один клик.
          </div>
        )}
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
            <label htmlFor="preset-select" className="field-label">Пресет под ваше железо</label>
            <select
              id="preset-select"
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
            <label htmlFor="default-model-input" className="field-label">Активная модель Ollama (или hf.co/…)</label>
            <input
              id="default-model-input"
              className="input"
              value={form.default_model}
              onChange={(e) => setForm({ ...form, default_model: e.target.value })}
            />
          </div>

          <div className="field-group">
            <label htmlFor="embedding-model-input" className="field-label">Модель эмбеддингов (CPU RAM, num_gpu=0)</label>
            <input
              id="embedding-model-input"
              className="input"
              value={form.embedding_model}
              onChange={(e) => setForm({ ...form, embedding_model: e.target.value })}
            />
          </div>

          <div className="field-group">
            <label htmlFor="vision-model-input" className="field-label">Vision-модель для баннеров (выгружается после шага)</label>
            <input
              id="vision-model-input"
              className="input"
              value={form.vision_model}
              onChange={(e) => setForm({ ...form, vision_model: e.target.value })}
            />
          </div>

          <div className="field-group">
            <label htmlFor="num-ctx-input" className="field-label">Контекст (num_ctx)</label>
            <input
              id="num-ctx-input"
              type="number"
              className="input"
              value={form.default_num_ctx}
              onChange={(e) => setForm({ ...form, default_num_ctx: Number(e.target.value) || 8192 })}
            />
          </div>

          <div className="field-group">
            <label htmlFor="whisper-model-select" className="field-label">Whisper (аудио/видео транскрибация)</label>
            <div style={{ display: "flex", gap: 8 }}>
              <select
                id="whisper-model-select"
                className="select"
                value={form.whisper_model}
                onChange={(e) => setForm({ ...form, whisper_model: e.target.value })}
              >
                <option value="base">base (быстрее)</option>
                <option value="small">small (баланс, реком.)</option>
                <option value="medium">medium (точнее)</option>
              </select>
              <select
                aria-label="Устройство Whisper"
                className="select"
                value={form.whisper_device}
                onChange={(e) => setForm({ ...form, whisper_device: e.target.value })}
              >
                <option value="cpu">CPU int8</option>
                <option value="cuda">CUDA (с откатом)</option>
              </select>
            </div>
          </div>

          <div className="field-group" style={{ gridColumn: "1 / -1" }}>
            <label htmlFor="searxng-url-input" className="field-label">Опциональный SearXNG URL (резервный поиск)</label>
            <input
              id="searxng-url-input"
              type="url"
              inputMode="url"
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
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
            aria-label="Имя модели для скачивания"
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
          Доступно на сервере Ollama ({installed.length}) — нажмите, чтобы сделать активной:
        </div>
        {installed.length === 0 ? (
          <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
            {modelsStatus?.health.reachable ? "Список установленных моделей пуст." : modelsStatus?.health.error}
          </div>
        ) : (
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {installed.map((m) => {
              const isSelected = form.default_model === m.name;
              const isVisionSelected = form.vision_model === m.name;
              const visionCapable = isLikelyVisionModel(m);
              const sizeTag = m.details?.parameter_size ? ` (${m.details.parameter_size})` : "";
              return (
                <div key={m.name} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                  <button
                    type="button"
                    className={`btn btn-sm${isSelected ? " btn-primary" : ""}`}
                    disabled={saving}
                    onClick={() => void handleSelectModel(m.name, "default_model")}
                    title={`Выбрать ${m.name} как основную модель`}
                  >
                    {m.name}
                    {sizeTag}
                    {isSelected ? " ✓" : ""}
                  </button>
                  {visionCapable && (
                    <button
                      type="button"
                      className={`btn btn-sm${isVisionSelected ? " btn-primary" : " btn-ghost"}`}
                      style={{ padding: "4px 6px", fontSize: 11.5 }}
                      disabled={saving}
                      onClick={() => void handleSelectModel(m.name, "vision_model")}
                      title={`Назначить ${m.name} как Vision-модель для анализа баннеров`}
                    >
                      <Eye size={12} /> {isVisionSelected ? "Vision ✓" : "Vision"}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
