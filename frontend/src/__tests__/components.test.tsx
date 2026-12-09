import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { CitationPanel } from "../components/CitationPanel";
import { DiffViewer } from "../components/DiffViewer";
import { MarkdownWithCitations } from "../components/MarkdownWithCitations";
import { RedlineChecklist } from "../components/RedlineChecklist";
import { SharedFolderView } from "../pages/SharedFolderView";
import { SmartFolderPage } from "../pages/SmartFolderPage";

describe("OllamaLawyer frontend components", () => {
  it("MarkdownWithCitations renders clickable [S1] badges and unverified warnings", () => {
    const onSelect = vi.fn();
    render(
      <MarkdownWithCitations
        content="Применить проценты по ст. 395 ГК РФ [S1] и проверить ст. 333 ГК РФ."
        unverifiedClaims={[
          { label: "ст. 333 ГК РФ", reason: "Не подтверждено источником", kind: "unverified_statute" },
        ]}
        activeCitationId={null}
        onSelectCitation={onSelect}
      />
    );

    const badge = screen.getByRole("button", { name: /S1/ });
    fireEvent.click(badge);
    expect(onSelect).toHaveBeenCalledWith("S1");
    expect(screen.getByText(/Требует проверки/i)).toBeInTheDocument();
    expect(screen.getAllByText(/ст\. 333 ГК РФ/).length).toBeGreaterThanOrEqual(2);
  });

  it("CitationPanel shows verbatim quotes, locators, URLs, and collapsible web queries audit", () => {
    render(
      <CitationPanel
        citations={[
          {
            id: "S1",
            title: "ГК РФ",
            locator: "Статья 395",
            quote: "Дословная цитата статьи 395 ГК РФ",
            origin: "web_search",
            url: "https://pravo.gov.ru/gk395",
            verified: true,
          },
        ]}
        unverifiedClaims={[]}
        webQueries={["ст 395 ГК РФ проценты (site:pravo.gov.ru)"]}
        activeCitationId="S1"
        onSelectCitation={() => {}}
      />
    );

    expect(screen.getByText("Дословная цитата статьи 395 ГК РФ")).toBeInTheDocument();
    expect(screen.getByText("Статья 395")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Открыть источник/i })).toHaveAttribute(
      "href",
      "https://pravo.gov.ru/gk395"
    );
    expect(screen.getByText(/Отправленные поисковые запросы/i)).toBeInTheDocument();
  });

  it("RedlineChecklist toggles edits and passes only selected edit IDs to onExportDocx", () => {
    const onExport = vi.fn();
    render(
      <RedlineChecklist
        edits={[
          {
            id: "E1",
            anchor_id: "P1",
            target_quote: "90 дней",
            replacement_text: "10 рабочих дней",
            comment: "Слишком длинный срок",
            risk_level: "high",
            legal_basis: "ст. 314 ГК РФ",
            citations: ["S1"],
            comment_only: false,
          },
          {
            id: "E2",
            anchor_id: "P4",
            target_quote: "3% в день",
            replacement_text: "0,1% в день",
            comment: "Завышенная неустойка",
            risk_level: "high",
            legal_basis: "ст. 333 ГК РФ",
            citations: ["S1"],
            comment_only: false,
          },
        ]}
        exporting={false}
        onExportDocx={onExport}
      />
    );

    const checkboxes = screen.getAllByRole("checkbox");
    expect(checkboxes).toHaveLength(2);
    // Uncheck E2
    fireEvent.click(checkboxes[1]);
    fireEvent.click(screen.getByRole("button", { name: /Скачать \.docx с правками/i }));
    expect(onExport).toHaveBeenCalledWith(["E1"]);
  });

  it("DiffViewer renders both side-by-side and unified views with high-risk badges", () => {
    render(
      <DiffViewer
        docV1Title="v1.docx"
        docV2Title="v2.pdf"
        diff={{
          summary: {
            total_blocks_v1: 1,
            total_blocks_v2: 1,
            unchanged_blocks: 0,
            changed_blocks: 1,
            high_risk_changes: 1,
            medium_risk_changes: 0,
            low_risk_changes: 0,
          },
          warnings: ["Распознано OCR"],
          changes: [
            {
              id: "D1",
              block_v1: 1,
              block_v2: 1,
              change_type: "replaced",
              old_text: "Поставщик вправе задержать на 5 дней",
              new_text: "Поставщик обязан поставить за 3 дня",
              word_diff: [
                { op: "equal", text: "Поставщик " },
                { op: "delete", text: "вправе" },
                { op: "insert", text: "обязан" },
              ],
              heuristic_risk: "high",
              risk_reasons: ["Изменена правовая модальность"],
            },
          ],
        }}
      />
    );

    expect(screen.getByText(/Распознано OCR/)).toBeInTheDocument();
    expect(screen.getByText(/Изменена правовая модальность/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Единый вид/i }));
    expect(screen.getByText("вправе")).toBeInTheDocument();
    expect(screen.getByText("обязан")).toBeInTheDocument();
  });

  it("SharedFolderView hides owner settings and displays offline guest banner", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        folder: {
          id: "f1",
          name: "Общее дело №7",
          description: "Материалы для коллеги",
          tags: ["суд"],
          notes_markdown: "Заметка коллеге",
        },
        documents: [
          {
            id: "d1",
            title: "иск.pdf",
            source_type: "file",
            mime_type: "application/pdf",
            is_template: false,
            status: "ready",
            created_at: "2026-12-09T12:00:00Z",
          },
        ],
        access_level: "qa",
        allow_file_download: false,
        expires_at: null,
      }),
    });
    vi.stubGlobal("fetch", mockFetch);

    render(<SharedFolderView token="tok123" />);
    expect(await screen.findByText("Общее дело №7")).toBeInTheDocument();
    expect(screen.getByText(/Гостевой доступ/i)).toBeInTheDocument();
    expect(screen.queryByText(/Настройки Ollama/i)).not.toBeInTheDocument();

    // I11: A Q&A error must NOT wipe the folder view — must show inline error while folder stays visible
    mockFetch.mockResolvedValueOnce({ ok: false, status: 500, json: async () => ({ detail: "Ollama недоступна" }) });
    fireEvent.change(screen.getByPlaceholderText(/Ваш вопрос/i), { target: { value: "Что в иске?" } });
    fireEvent.click(screen.getByRole("button", { name: /Спросить/i }));
    expect(await screen.findByText(/Ollama недоступна/)).toBeInTheDocument();
    expect(screen.getByText("Общее дело №7")).toBeInTheDocument();
    vi.unstubAllGlobals();
  });

  it("SmartFolderPage background polling does not clobber unsaved notes edits (I2)", async () => {
    let callCount = 0;
    const mockFetch = vi.fn().mockImplementation(async () => {
      callCount += 1;
      return {
        ok: true,
        json: async () => ({
          id: "f-poll",
          name: "Папка с заметками",
          description: "",
          tags: [],
          notes_markdown: "Исходная заметка",
          created_at: "2026-12-09T12:00:00Z",
          updated_at: "2026-12-09T12:00:00Z",
          documents: [
            {
              id: "d-proc",
              title: "scan.pdf",
              source_type: "file",
              mime_type: "application/pdf",
              is_template: false,
              status: callCount === 1 ? "processing" : "ready",
              created_at: "2026-12-09T12:00:00Z",
            },
          ],
          share_links: [],
        }),
      };
    });
    vi.stubGlobal("fetch", mockFetch);

    render(
      <SmartFolderPage
        folderId="f-poll"
        offlineMode={false}
        lanIps={["127.0.0.1"]}
        serverPort={8000}
        lanEnabled={false}
        onFoldersChanged={() => {}}
        onCitationsUpdate={() => {}}
        activeCitationId={null}
        onSelectCitation={() => {}}
      />
    );

    const textarea = (await screen.findByPlaceholderText(/Ключевые реквизиты/i)) as HTMLTextAreaElement;
    expect(textarea.value).toBe("Исходная заметка");

    fireEvent.change(textarea, { target: { value: "Черновик пользователя — не стирать!" } });
    expect(textarea.value).toBe("Черновик пользователя — не стирать!");

    // Wait for background poll (1500ms interval) to complete and transition scan.pdf -> ready
    await waitFor(() => expect(screen.getByText("ready")).toBeInTheDocument(), { timeout: 3500 });
    expect(textarea.value).toBe("Черновик пользователя — не стирать!");
    vi.unstubAllGlobals();
  });
});
