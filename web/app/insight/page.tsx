"use client";
/**
 * web/app/insight/page.tsx
 * ─────────────────────────
 * M3: NL-to-SQL chat interface, backed by persistent conversations
 * (api/app/modules/chat/) with realtime messaging over Socket.IO
 * (api/app/modules/chat/socket_handlers.py) — long-polling first, upgrading
 * to WebSocket when available (socket.io-client's default behavior).
 *
 * FLOW:
 *   1.  User opens the page → sidebar lists past conversations (REST);
 *       SourceSelector asks them to pick a datasource + schema for a new one.
 *   2.  Picking a source/schema → POST /nl-query/{id}/index (background),
 *       then POST /chat/conversations to create the conversation row (REST).
 *   3.  Sending a message emits "send_message" over the socket; the backend
 *       streams back typed events (start/intent/tables/sql/result/narrative/
 *       error/done) as the LangGraph pipeline completes each stage —
 *       rendered as progressive stage indicators, not one static spinner.
 *   4.  Selecting a past conversation from the sidebar replays its history
 *       via GET /chat/conversations/{id}.
 *   5.  Feedback buttons record is_correct via POST /nl-query/{id}/feedback/{qid};
 *       a thumbs-down then opens FeedbackReasonModal to ask why.
 */

import { useState, useEffect, useRef, useCallback, useMemo, Suspense } from "react";
import type { SetStateAction } from "react";
import ReasoningTrace, { ReasoningStep } from "@/app/component/insight/ReasoningTrace";
import { useSearchParams, useRouter } from "next/navigation";
import { useDatasources } from "@/lib/hooks/useDatasources";
import useSWR, { mutate } from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import ErrorNotice from "@/app/component/common/ErrorNotice";
import { toErrorMessage } from "@/lib/utils/error.utils";
import {
  ANY_MENTION_RE,
  mentionRegex,
  renderMentions,
} from "@/app/component/glossary/MentionText";
import DBLogo from "@/app/component/datasource/DBLogo";
import SqlBlock from "@/app/component/insight/SqlBlock";
import SchemaExplorationCard, { SchemaOnlyIndicator } from "@/app/component/insight/SchemaExplorationCard";
import VisualizationRenderer from "@/app/component/visualization/VisualizationRenderer";
import InsightViewer from "@/app/component/insight/InsightViewer";
import SaveInsightModal from "@/app/component/insight/SaveInsightModal";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import FeedbackReasonModal, {
  type FeedbackDetail,
} from "@/app/component/insight/FeedbackReasonModal";
import DownloadOrSharePopup from "@/app/component/insight/DownloadOrSharePopup";
import GlossaryMentionPicker from "@/app/component/glossary/GlossaryMentionPicker";
import { get, post } from "@/lib/utils/fetch.utils";
import { getSocket } from "@/lib/utils/socket.utils";
import { toast } from "@/lib/utils/toast.utils";
import { renderMarkdown } from "@/lib/utils/markdown.utils";
import { renderVisualizationToPng } from "@/lib/utils/chart-image.utils";
import {
  getDatasources,
  postIndexSchema,
  postNLQueryFeedback,
  postConversation,
  matchesConversationsList,
  getConversation,
  matchesInsightsList,
  getArtifacts,
  getArtifactDownloadUrl,
  postChartImageArtifact,
  postCsvArtifact,
  getNLQuerySuggestions,
} from "@/config/url.config";
import type {
  ConversationSummary,
  ConversationDetail,
  ChatMessageRecord,
  CreateConversationPayload,
  StartEvent,
  IntentEvent,
  InterpretationEvent,
  RequestInterpretation,
  TablesEvent,
  SqlEvent,
  ResultEvent,
  NarrativeEvent,
  NarrativeChunkEvent,
  VisualizationEvent,
  ChatErrorEvent,
  DoneEvent,
  CancelledEvent,
  ExportReadyEvent,
  ExportedArtifact,
  SchemaExplorationEvent,
  SchemaExplorationResponse,
} from "@/lib/types/interface/features/chat.interface";
import type { Visualization } from "@/lib/types/interface/features/visualization.interface";
import type { GlossaryTerm } from "@/lib/types/interface/features/glossary.interface";
import type { ArtifactDownloadResult } from "@/lib/types/interface/features/artifact.interface";
import type { CsvArtifactPayload } from "@/lib/types/interface/features/artifact.interface";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

interface Datasource {
  id: string;
  name: string;
  engine: string;
  host: string;
  port: number;
  database_name: string;
  default_schema: string | null;
  // Optional, matching DatasourceRecord — the API omits it entirely for a
  // datasource that has never been tested. Declaring it required made this
  // local shape narrower than what useDatasources actually returns.
  last_test_status?: string | null;
}

// Mirrors datasource/page.tsx's ENGINE_DISPLAY — same slug/letter/color per
// engine so the DBLogo (Oracle/PostgreSQL/SQL Server icon) matches across
// both pages.
const ENGINE_LOGO: Record<
  string,
  { slug: string; letter: string; color: string }
> = {
  oracle: { slug: "oracle", letter: "O", color: "var(--engine-oracle)" },
  postgresql: {
    slug: "postgres",
    letter: "P",
    color: "var(--engine-postgresql)",
  },
  mssql: { slug: "sqlserver", letter: "S", color: "var(--engine-mssql)" },
  delta_lakehouse: {
    slug: "delta_lakehouse",
    letter: "Δ",
    color: "var(--engine-delta)",
  },
};

interface NLQueryResponse {
  query_id: string;
  question: string;
  sql: string;
  columns: string[];
  rows: unknown[][];
  row_count: number;
  exec_ms: number;
  narrative: string;
  tables_used: string[];
  model_used: string | null;
  visualization?: Visualization | null;
  /** PDF/Excel files the report-export agent tool loop generated for this turn, if any. */
  exportArtifacts?: ExportedArtifact[];
}

/** U1 — one node visit in the pipeline's reasoning trace (backend `step` event). */
type StepEvent = ReasoningStep;

interface Message {
  role: "user" | "assistant";
  text: string;
  /** How the backend interpreted this turn's request (assistant messages only). */
  interpretation?: RequestInterpretation | null;
  queryResult?: NLQueryResponse;
  /**
   * A `@schema-exploration` turn: the validated structured answer, rendered
   * by SchemaExplorationCard instead of QueryResultCard. `text` still holds
   * the markdown summary the backend wrote for clients without the card.
   */
  schemaExploration?: SchemaExplorationResponse;
  error?: string;
  /** Stopped by the user mid-generation — distinct from `error` (not a failure). */
  cancelled?: boolean;
  /** U1 — the reasoning trace for this turn, kept so it stays inspectable after completion. */
  steps?: ReasoningStep[];
  /**
   * User turns sent from this tab: the keywords of the glossary terms that
   * were attached, so the bubble highlights exactly those "@keyword" tokens.
   * Absent on turns loaded from history (attachments are not stored) — the
   * bubble then highlights any "@word".
   */
  mentions?: string[];
}

/** In-flight assistant turn — progressively filled in as socket events arrive. */
interface PendingTurn {
  question: string;
  intent?: string;
  /** From the `interpretation` socket event, once the question resolver decided. */
  interpretation?: RequestInterpretation;
  tables?: string[];
  sql?: string;
  result?: ResultEvent;
  visualization?: Visualization;
  narrative?: string;
  narrativeComplete?: boolean;
  exportArtifacts?: ExportedArtifact[];
  /** U1 — steps accumulated so far this turn, in arrival order. */
  steps?: ReasoningStep[];
  /** @schema-exploration — arrives on its own event, right before `narrative`. */
  schemaExploration?: SchemaExplorationResponse;
  /**
   * Id of THIS turn's user message (from `start`). Reconciliation looks the
   * reply up by it — matching on the question text found an OLDER reply
   * whenever the same question had been asked before (every Retry does that).
   */
  userMessageId?: string;
}

// Mirrors api/app/modules/nl_query/intent/deterministic.py's
// SCHEMA_EXPLORATION_TOKEN_RE — used only to show the "Schema only" indicator
// while the token sits in the composer. The backend is the one that decides.
const SCHEMA_EXPLORATION_TOKEN_RE = /(?<![\w@.])@schema[-_]?exploration(?![\w-])/i;

// Matches chat/service.py's run_message_pipeline() CancelledError handler,
// which persists a stopped-mid-generation turn with this exact
// error_message string — distinguished here so reloading a conversation
// doesn't render a past cancellation as a red error bubble.
const CANCELLED_MARKER = "Cancelled by user";

/** Converts one persisted ChatMessageRecord into the local Message shape used for rendering. */
function chatMessageToLocal(m: ChatMessageRecord): Message {
  if (m.role === "user") return { role: "user", text: m.content };
  const interpretation = m.interpretation ?? null;
  if (m.error_message === CANCELLED_MARKER)
    return { role: "assistant", text: m.content, cancelled: true, interpretation };
  if (m.error_message)
    return { role: "assistant", text: "", error: m.error_message, interpretation };
  // A @schema-exploration turn persists its structured answer in its own
  // column; a reload renders the same cards the live turn did.
  if (m.schema_exploration)
    return { role: "assistant", text: m.content, schemaExploration: m.schema_exploration, interpretation };
  return {
    role: "assistant",
    text: m.content,
    interpretation,
    queryResult: {
      query_id: m.query_id ?? m.id,
      question: "",
      sql: m.sql ?? "",
      columns: m.columns ?? [],
      rows: m.rows ?? [],
      row_count: m.row_count ?? 0,
      exec_ms: m.exec_ms ?? 0,
      narrative: m.content,
      tables_used: m.tables_used ?? [],
      model_used: null,
      visualization: m.visualization ?? null,
    },
  };
}

/**
 * Scans a (small, recent) slice of messages for the assistant reply that
 * answers the stranded turn, then checks whether the very next message is the
 * assistant's reply to it — returns null if the pipeline hasn't finished yet.
 *
 * Matches the turn's own user-message id when known. Matching on the question
 * TEXT alone is wrong whenever the same question was asked earlier in the
 * conversation (Retry re-sends it verbatim): this turn's user row is not
 * committed until the turn finishes, so the text match found the PREVIOUS
 * ask and returned its old reply as this turn's answer.
 */
function findResolvedReply(
  messages: ChatMessageRecord[],
  question: string,
  userMessageId?: string,
): ChatMessageRecord | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const isThisTurn = userMessageId
      ? messages[i].id === userMessageId
      : messages[i].role === "user" && messages[i].content === question;
    if (isThisTurn) {
      const next = messages[i + 1];
      return next && next.role === "assistant" ? next : null;
    }
  }
  return null;
}

// Mirrors agent/state.py's SQL_INTENTS — only these intents ever reach
// table_selector/sql_generator. Everything else (conversational, ambiguous,
// schema_exploration) leaves intent_classifier for another node, so
// showing a SQL-pipeline label ("Selecting relevant tables…") for them would
// describe a stage that's never actually going to run.
const SQL_INTENTS = new Set([
  "data_retrieval",
  "aggregation",
  "trend_analysis",
  "comparison",
  "anomaly_detection",
]);

function pendingStageLabel(p: PendingTurn): string {
  // @schema-exploration never runs SQL — its only stage is reading metadata.
  if (p.intent === "schema_exploration") return "Reading the data dictionary…";
  if (p.visualization) return "Writing summary…";
  if (p.result) return "Building visualization…";
  if (p.sql) return "Running query…";
  if (p.tables) return "Generating SQL…";
  if (p.intent)
    return SQL_INTENTS.has(p.intent)
      ? "Selecting relevant tables…"
      : "Thinking…";
  return "Understanding your question…";
}

// ---------------------------------------------------------------------------
// Source selector modal
// ---------------------------------------------------------------------------

interface SourceSelectorProps {
  onSelect: (ds: Datasource, schema: string) => void;
}

function SourceSelector({ onSelect }: SourceSelectorProps) {
  const [selected, setSelected] = useState<Datasource | null>(null);
  // Shared hook, not a local useSWR — this component and the datasource page
  // subscribe to the same SWR key, and SWR's cache identity is the key alone.
  // When each declared its own fetcher (one unwrapping the { data, count }
  // envelope, one not), whichever fetched last decided the shape the other
  // read — which crashed the datasource page. See useDatasources' docstring.
  const {
    datasources,
    isLoading: loading,
    error,
  } = useDatasources({ connectedOnly: true });

  useEffect(() => {
    if (!selected && datasources.length === 1) setSelected(datasources[0]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datasources]);

  if (loading) {
    return (
      <div className="chat-empty fade-up" style={{ textAlign: "center" }}>
        <div className="thinking">
          Loading data sources{" "}
          <span className="dots">
            <i />
            <i />
            <i />
          </span>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="chat-empty fade-up">
        <div className="es-ic">
          <Icon name="warning" size={22} />
        </div>
        <h3>Could not load data sources</h3>
        <p>
          {error instanceof Error
            ? error.message
            : "Failed to load datasources"}
        </p>
      </div>
    );
  }

  if (datasources.length === 0) {
    return (
      <div className="chat-empty fade-up">
        <div className="es-ic">
          <Icon name="database" size={22} />
        </div>
        <h3>No Active Datasources</h3>
        <p>
          Go to <strong>Data Source</strong> in the sidebar, connect a
          datasource, and test it before returning here.
        </p>
      </div>
    );
  }

  return (
    <div className="chat-empty fade-up">
      {/* The header is centred over the 480px selector column below it, rather
          than left-aligned against the wider .chat-empty container — otherwise
          the title block and the cards read as two different columns. */}
      <div className="hi" style={{ justifyContent: "center" }}>
        <div style={{ textAlign: "center" }}>
          <h2>Pick a Datasource</h2>
          <p className="lead" style={{ marginTop: 4 }}>
            Select which connected datasource to query.
          </p>
        </div>
      </div>

      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 10,
          width: "100%",
          maxWidth: 480,
          margin: "0 auto",
        }}
      >
        {/* Datasource list */}

        {datasources.map((ds) => {
          const logo = ENGINE_LOGO[ds.engine] ?? {
            slug: ds.engine,
            letter: "?",
            color: "var(--engine-unknown)",
          };
          return (
            <button
              key={ds.id}
              className={
                "card card-pad" +
                (selected?.id === ds.id ? " border-accent" : "")
              }
              style={{
                display: "flex",
                alignItems: "center",
                gap: 12,
                cursor: "pointer",
                textAlign: "left",
                border:
                  selected?.id === ds.id
                    ? "2px solid var(--accent)"
                    : undefined,
                background:
                  selected?.id === ds.id ? "var(--accent-soft)" : undefined,
              }}
              onClick={() => setSelected(ds)}
            >
              <DBLogo
                slug={logo.slug}
                letter={logo.letter}
                color={logo.color}
                size={36}
                radius={8}
              />
              <div>
                <div style={{ fontWeight: 600, fontSize: 14 }}>{ds.name}</div>
                <div
                  style={{
                    fontSize: 12,
                    color: "var(--text-faint)",
                    fontFamily: "var(--font-mono)",
                  }}
                >
                  {ds.engine} · {ds.host}/{ds.database_name}
                </div>
              </div>
              {selected?.id === ds.id && (
                <Icon
                  name="check"
                  size={16}
                  style={{ marginLeft: "auto", color: "var(--accent)" }}
                />
              )}
            </button>
          );
        })}

        <button
          className="btn btn-primary"
          disabled={!selected?.default_schema}
          onClick={() =>
            selected?.default_schema &&
            onSelect(selected, selected.default_schema)
          }
          style={{ marginTop: 8 }}
        >
          <Icon name="sparkle" size={14} /> Start Exploring
        </button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Query result card
// ---------------------------------------------------------------------------

/**
 * "Interpreted as …" under a user's question (2026-10-29).
 *
 * A follow-up may be rewritten into a standalone question before SQL is
 * generated, and a short request ("show me only …") may instead be treated as
 * a new question. Either way the user could not see WHICH request was
 * answered, so a dropped earlier restriction was invisible. Shows:
 *   - the rewritten question, when the backend changed the wording;
 *   - "Answered as a new question", when a request that read like a
 *     refinement was rechecked against the conversation and still judged
 *     standalone — the case where earlier filters are NOT carried over.
 * Renders nothing otherwise (most turns), and for turns with no record.
 */
function InterpretationNote({
  interpretation,
}: {
  interpretation?: RequestInterpretation | null;
}) {
  if (!interpretation) return null;
  let label: string | null = null;
  let detail: string | null = null;
  if (interpretation.rewritten && interpretation.effective_question) {
    label = "Interpreted as";
    detail = interpretation.effective_question;
  } else if (interpretation.refinement_reviewed && interpretation.relation === "new_topic") {
    label = "Answered as a new question";
    detail = "earlier filters from this conversation were not applied";
  }
  if (!label) return null;
  return (
    <div
      className="fade-up"
      title="How InsightX understood this request before generating SQL"
      style={{
        marginTop: 6,
        fontSize: 12,
        lineHeight: 1.45,
        color: "var(--text-faint)",
        textAlign: "right",
      }}
    >
      <span style={{ fontWeight: 600 }}>{label}:</span> {detail}
    </div>
  );
}

/**
 * Standalone retry affordance for the turns that DON'T render a
 * QueryResultCard — errored and cancelled ones, which are exactly the turns
 * most worth re-running. (The successful case has the same button inline in
 * the card's meta row so it sits with the other per-answer actions.)
 *
 * Renders nothing when the question can't be resolved — see questionForTurn.
 */
function RetryButton({
  question,
  disabled,
  onRetry,
}: {
  question: string;
  disabled?: boolean;
  onRetry: (question: string) => void;
}) {
  if (!question) return null;
  return (
    <div style={{ marginTop: 10 }}>
      <button
        className="btn btn-subtle btn-sm"
        onClick={() => onRetry(question)}
        disabled={disabled}
        title={
          disabled
            ? "Wait for the current query to finish"
            : "Run this question again"
        }
      >
        <Icon name="refresh" size={13} /> Retry
      </button>
    </div>
  );
}

function QueryResultCard({
  result,
  onFeedback,
  question,
  conversationId,
  datasourceId,
  onRetry,
  retryDisabled,
}: {
  result: NLQueryResponse;
  datasourceId: string;
  // Returns a promise so the card can await the result before rendering
  // "Marked as correct" — see handleFeedback below.
  // `detail` carries the reasons/comment from FeedbackReasonModal; it is only
  // ever sent with isCorrect=false.
  onFeedback: (
    queryId: string,
    isCorrect: boolean,
    detail?: FeedbackDetail,
  ) => Promise<void>;
  /** The NL question that produced this result — used to pre-fill the Save-as-Insight title. */
  question: string;
  conversationId: string | null;
  /** Re-run this turn's question. Omitted (or question empty) hides the button. */
  onRetry?: (question: string) => void;
  /** True while another turn is in flight — the backend allows only one run
   *  per conversation, so retry has to respect the same guard send() does. */
  retryDisabled?: boolean;
}) {
  const [feedbackGiven, setFeedbackGiven] = useState<boolean | null>(null);
  // Thumbs-down follow-up: the "why?" dialog, and whether a reason was sent
  // (hides the "Add a reason" link once it has been).
  const [showReasonModal, setShowReasonModal] = useState(false);
  const [reasonSent, setReasonSent] = useState(false);
  const [showTablePopup, setShowTablePopup] = useState(false);
  const [showChartPopup, setShowChartPopup] = useState(false);
  // No per-turn "Save as insight" state — versioning applies to REPORTS, not
  // to individual chat turns. The single save entry point is the composer's
  // SaveInsightModal (whole conversation → new report or new version).

  const { trigger: triggerSaveCsv } = useSWRMutation(
    postCsvArtifact(),
    (url: string, { arg }: { arg: CsvArtifactPayload }) =>
      post<unknown, CsvArtifactPayload>(url, arg),
  );
  const { trigger: triggerSaveChartImage } = useSWRMutation(
    postChartImageArtifact(),
    (url: string, { arg }: { arg: FormData }) =>
      post<unknown, FormData>(url, arg),
  );

  const handleFeedback = async (isCorrect: boolean) => {
    // Await BEFORE showing "Marked as correct". This used to set the label
    // first and fire-and-forget the request, so a failure — which was every
    // thumbs-click on a reloaded conversation while query_id was missing from
    // the API response — still rendered as success and the rating was silently
    // never recorded. onFeedback rejects on a failed request.
    try {
      await onFeedback(result.query_id, isCorrect);
      setFeedbackGiven(isCorrect);
      // A thumbs-down is saved FIRST, then the user is asked why — so closing
      // the dialog never loses the rating itself.
      if (!isCorrect) setShowReasonModal(true);
    } catch {
      // Leave the buttons active so the user can retry; the page-level handler
      // owns surfacing the failure.
    }
  };

  // Re-sends the thumbs-down with its reasons; the endpoint overwrites the
  // bare rating saved above. Rejects on failure so the dialog stays open.
  const handleReasonSubmit = async (detail: FeedbackDetail) => {
    await onFeedback(result.query_id, false, detail);
    setReasonSent(true);
    toast.success("Thanks — your feedback was recorded.");
  };

  async function handleSaveTableToShared() {
    try {
      // conversation_id is REQUIRED for the "Shared files" drawer's
      // per-chat scoping to work. If we don't send it, the backend
      // stores conversation_id=NULL on the row, the drawer's
      // conversation-filtered query returns empty, and the file
      // effectively vanishes from the UI even though it's in MinIO.
      // Silently omitting it is what caused the "nothing shows up"
      // report; always send it explicitly.
      await triggerSaveCsv({
        title:
          result.question || result.narrative.slice(0, 60) || "Query result",
        columns: result.columns,
        rows: result.rows,
        message_id: result.query_id,
        conversation_id: conversationId,
      });
      // Refresh the Shared Files drawer for the currently active
      // conversation — same key the drawer subscribes to, so an
      // already-open drawer picks up the new artifact immediately.
      mutate(getArtifacts(50, 0, conversationId));
      toast.success("Saved to Shared files.");
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Failed to save to Shared files",
      );
    }
  }

  async function handleSaveChartToShared() {
    if (!result.visualization) return;
    try {
      const blob = await renderVisualizationToPng(result.visualization);
      if (!blob) {
        toast.error("Could not render this chart as an image.");
        return;
      }
      const form = new FormData();
      form.append("file", blob, "chart.png");
      form.append("title", result.visualization.title || "Chart");
      form.append("message_id", result.query_id);
      // Same reason as handleSaveTableToShared above — missing this
      // makes the artifact conversation-less on the server, and the
      // Shared Files drawer's per-chat filter hides it. FormData
      // requires string values, so we only append when we actually
      // have a conversation.
      if (conversationId) {
        form.append("conversation_id", conversationId);
      }
      await triggerSaveChartImage(form);
      // Refresh the Shared Files drawer for the currently active
      // conversation — same key the drawer subscribes to, so an
      // already-open drawer picks up the new artifact immediately.
      mutate(getArtifacts(50, 0, conversationId));
      toast.success("Saved to Shared files.");
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Failed to save to Shared files",
      );
    }
  }

  async function handleDownloadChart() {
    if (!result.visualization) return;
    try {
      const blob = await renderVisualizationToPng(result.visualization);
      if (!blob) {
        toast.error("Could not render this chart as an image.");
        return;
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${(result.visualization.title || "chart").replace(/[^a-z0-9]+/gi, "_")}.png`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Failed to render chart image",
      );
    }
  }

  // The visualization's own data_table component already renders a nicer
  // (paginated, format-aware) table than the raw grid below — showing both
  // would just be the same rows twice. Charts (pie/bar/etc.) keep the raw
  // grid underneath as a "see the actual numbers" detail view.
  const showRawTable =
    result.columns.length > 0 && result.visualization?.vizType !== "data_table";

  return (
    <div className="insight-body fade-up">
      {/* Narrative */}
      <div className="insight-narrative" style={{ lineHeight: "1.65" }}>
        {renderMarkdown(result.narrative)}
      </div>

      {/* Visualization — VisualizationRenderer supplies its own card shell
          (VizCard). The download button below is an external overlay
          rather than something added inside VisualizationRenderer itself,
          so this works without needing to modify that component.

          The button + popup live inside their OWN inline-block positioning
          shell (`chartPopupAnchor`) whose only role is to be the popup's
          `top: 100%` reference. Before, the popup's `top: 100%` resolved
          against the whole visualization card (the outer relative div),
          which put the menu at the bottom of the chart instead of directly
          under the button — the bug the user reported.

          Data-table vizType path: `data_table` visualizations are tabular,
          not chart-like, so "Save as image" is the wrong offering (PNG of
          a table looks bad and the API path was PNG-only). Detect and
          swap the popup's label + handlers to the CSV route. */}
      {result.visualization && (
        <div style={{ position: "relative" }}>
          <div
            className="chart-popup-anchor"
            style={{
              position: "absolute",
              top: 10,
              right: 10,
              zIndex: 5,
              display: "inline-block",
            }}
          >
            <button
              className="icon-btn"
              title={
                result.visualization.vizType === "data_table"
                  ? "Download or share this table"
                  : "Download or share this chart"
              }
              // stopPropagation so this click does not also reach the
              // popup's document-level outside-click listener, which would
              // close the popup and let this toggle immediately reopen it —
              // making the button unable to dismiss its own popover.
              onClick={(e) => {
                e.stopPropagation();
                setShowChartPopup((s) => !s);
              }}
              style={{
                background: "var(--surface)",
                border: "1px solid var(--border-soft)",
              }}
            >
              <Icon name="download" size={14} />
            </button>
            {showChartPopup &&
              (result.visualization.vizType === "data_table" ? (
                // Table vizType — save as CSV, not image. Uses the exact
                // same handlers as the raw table download below, so both
                // paths converge on one CSV write.
                <DownloadOrSharePopup
                  downloadLabel="Download CSV"
                  onDownload={() => downloadCSV(result)}
                  onSaveToShared={handleSaveTableToShared}
                  onClose={() => setShowChartPopup(false)}
                />
              ) : (
                <DownloadOrSharePopup
                  downloadLabel="Download image"
                  onDownload={handleDownloadChart}
                  onSaveToShared={handleSaveChartToShared}
                  onClose={() => setShowChartPopup(false)}
                />
              ))}
          </div>
          <VisualizationRenderer {...result.visualization} />
        </div>
      )}

      {/* Report exports (PDF/Excel) — already saved to Shared Files by the
          time this renders; the button here is just the "or download it
          now" half of the save-vs-download choice. */}
      {result.exportArtifacts && result.exportArtifacts.length > 0 && (
        <div
          className="row"
          style={{ gap: 8, flexWrap: "wrap", marginBottom: 12 }}
        >
          {result.exportArtifacts.map((a) => (
            <button
              key={a.id}
              className="btn btn-subtle btn-sm"
              onClick={() => downloadExportedArtifact(a)}
              title={`${a.filename} — also saved to Shared Files`}
            >
              <Icon name="download" size={13} />{" "}
              {a.artifact_type === "pdf_report"
                ? "Download PDF"
                : "Download Excel"}
            </button>
          ))}
        </div>
      )}

      {/* Result table */}
      {showRawTable && (
        <div className="insight-card">
          <div className="insight-card-head">
            <Icon name="table" />
            Result set
            <span className="pill" style={{ marginLeft: 8 }}>
              {result.row_count.toLocaleString()} rows
            </span>
            <div
              className="toolbar"
              style={{ marginLeft: "auto", position: "relative" }}
            >
              <button
                className="icon-btn"
                title="Download or share this table"
                onClick={(e) => {
                  e.stopPropagation();   // see the chart popup trigger above
                  setShowTablePopup((s) => !s);
                }}
              >
                <Icon name="download" size={15} />
              </button>
              {showTablePopup && (
                <DownloadOrSharePopup
                  downloadLabel="Download CSV"
                  onDownload={() => downloadCSV(result)}
                  onSaveToShared={handleSaveTableToShared}
                  onClose={() => setShowTablePopup(false)}
                />
              )}
            </div>
          </div>
          <div
            className="insight-table"
            style={{ maxHeight: 380, overflowY: "auto" }}
          >
            <table>
              <thead>
                <tr>
                  {result.columns.map((c, i) => (
                    <th key={i}>{c}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {result.rows.slice(0, 200).map((row, i) => (
                  <tr key={i}>
                    {(row as unknown[]).map((cell, j) => (
                      <td key={j}>{cell == null ? "—" : String(cell)}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            {result.rows.length > 200 && (
              <div
                style={{
                  padding: "8px 12px",
                  fontSize: 12,
                  color: "var(--text-faint)",
                }}
              >
                Showing first 200 of {result.row_count.toLocaleString()} rows.
              </div>
            )}
          </div>
        </div>
      )}

      {/* SQL block — only when SQL was actually generated (e.g. a blocked/errored turn has none) */}
      {result.sql && <SqlBlock sql={result.sql} />}

      {/* Meta row */}
      <div className="insight-meta">
        <span>
          <Icon name="table" /> {result.row_count.toLocaleString()} rows
        </span>
        <span>
          <Icon name="clock" /> {(result.exec_ms / 1000).toFixed(2)}s
        </span>
        {result.model_used && (
          <span style={{ fontFamily: "var(--font-mono)", fontSize: 11 }}>
            {result.model_used}
          </span>
        )}
        {/* Retry — re-runs the same question as a NEW turn (the original
            answer stays in the thread). Sits before the feedback span, which
            claims marginLeft:auto to right-align itself. */}
        {onRetry && question && (
          <button
            className="btn btn-subtle btn-sm"
            onClick={() => onRetry(question)}
            disabled={retryDisabled}
            title={
              retryDisabled
                ? "Wait for the current query to finish"
                : "Run this question again"
            }
          >
            <Icon name="refresh" size={13} /> Retry
          </button>
        )}
        {/* Feedback */}
        {feedbackGiven === null ? (
          <span
            style={{
              marginLeft: "auto",
              display: "flex",
              gap: 6,
              alignItems: "center",
            }}
          >
            <span style={{ fontSize: 12, color: "var(--text-faint)" }}>
              Was this correct?
            </span>
            <button
              className="btn btn-subtle btn-sm"
              onClick={() => handleFeedback(true)}
              title="Correct answer"
            >
              <Icon name="check" size={13} /> Yes
            </button>
            <button
              className="btn btn-subtle btn-sm"
              onClick={() => handleFeedback(false)}
              title="Incorrect answer"
            >
              <Icon name="x" size={13} /> No
            </button>
          </span>
        ) : (
          <span
            style={{
              marginLeft: "auto",
              fontSize: 12,
              color: feedbackGiven ? "var(--success)" : "var(--text-faint)",
            }}
          >
            {feedbackGiven ? "✓ Marked as correct" : "✗ Marked as incorrect"}
            {/* Reopen the dialog if it was skipped. */}
            {feedbackGiven === false && !reasonSent && (
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                style={{ marginLeft: 6 }}
                onClick={() => setShowReasonModal(true)}
              >
                Add a reason
              </button>
            )}
          </span>
        )}
      </div>

      {showReasonModal && (
        <FeedbackReasonModal
          question={question}
          onSubmit={handleReasonSubmit}
          onClose={() => setShowReasonModal(false)}
        />
      )}

      {/* NO per-turn "Save as insight" button here — versioning applies to
          REPORTS, not to individual chat turns. The single Save entry point is
          the composer bar's "Save as insight" button, which opens
          SaveInsightModal with a "Create new report / Update existing report"
          radio so the whole conversation is rendered into a fresh PDF (either
          as v1 of a new report or v{n+1} of an existing one). */}
    </div>
  );
}

// ---------------------------------------------------------------------------
// CSV download helper
// ---------------------------------------------------------------------------

function downloadCSV(result: NLQueryResponse) {
  const header = result.columns.join(",");
  const body = result.rows
    .map((row) =>
      (row as unknown[])
        .map((cell) => {
          const s = cell == null ? "" : String(cell);
          return s.includes(",") || s.includes('"')
            ? `"${s.replace(/"/g, '""')}"`
            : s;
        })
        .join(","),
    )
    .join("\n");
  const blob = new Blob([header + "\n" + body], { type: "text/csv" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `insightx_${Date.now()}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

/**
 * Downloads a PDF/Excel report the export tool loop generated (see
 * ExportedArtifact) — resolves a short-lived pre-signed MinIO URL then
 * hands off to the browser, same pattern as Modals.tsx's ArtifactsDrawer
 * handleDownload. It's already archived to Shared Files by the time this
 * button renders (see chat/service.py's export_ready event), so this is
 * purely the "download it now" half of the save-vs-download choice.
 */
async function downloadExportedArtifact(artifact: ExportedArtifact) {
  try {
    const result = await get<ArtifactDownloadResult>(
      getArtifactDownloadUrl(artifact.id),
    );
    const a = document.createElement("a");
    a.href = result.download_url;
    a.download = artifact.filename;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.click();
  } catch (err) {
    console.error("[InsightX] Failed to download exported artifact:", err);
  }
}

// ---------------------------------------------------------------------------
// Socket wiring hook
// ---------------------------------------------------------------------------

interface ChatSocketHandlers {
  /** Whether events for this conversation belong on screen right now. */
  isShownChat: (conversationId: string) => boolean;
  onStart: (e: StartEvent) => void;
  onIntent: (e: IntentEvent) => void;
  onInterpretation: (e: InterpretationEvent) => void;
  onTables: (e: TablesEvent) => void;
  onStep: (e: StepEvent) => void;
  onSql: (e: SqlEvent) => void;
  onResult: (e: ResultEvent) => void;
  onVisualization: (e: VisualizationEvent) => void;
  onNarrativeChunk: (e: NarrativeChunkEvent) => void;
  onNarrative: (e: NarrativeEvent) => void;
  onError: (e: ChatErrorEvent) => void;
  onDone: (e: DoneEvent) => void;
  onCancelled: (e: CancelledEvent) => void;
  onExportReady: (e: ExportReadyEvent) => void;
  onSchemaExploration: (e: SchemaExplorationEvent) => void;
}

/**
 * Registers the chat event listeners exactly once (the ref indirection
 * avoids stale closures without re-subscribing on every render — handlers
 * passed in each render are always the ones actually invoked).
 */
function useChatSocket(
  conversationId: string | null,
  handlers: ChatSocketHandlers,
) {
  const handlersRef = useRef(handlers);
  handlersRef.current = handlers;

  // Connection status is surfaced (not just logged) because a failed/refused
  // handshake — e.g. an auth-cookie or CORS-origin mismatch — otherwise looks
  // identical to a user's message silently doing nothing when they hit send.
  const [connected, setConnected] = useState(false);
  const [connectError, setConnectError] = useState<string | null>(null);

  useEffect(() => {
    const socket = getSocket();
    setConnected(socket.connected);

    // A run keeps going after the user switches chats, and its events reach
    // this tab regardless. Each one names its conversation, so an event for a
    // chat no longer on screen is dropped here: it would otherwise add a false
    // "could not be displayed" error, or its reply, to the chat being read.
    // The record is safe in the database and appears when that chat is reopened.
    // An event with no id (a refusal before any run started) answers this tab.
    const forShownChat =
      <E,>(handle: (e: E) => void) =>
      ({ conversation_id: eventChat, ...event }: E & { conversation_id?: string }) => {
        if (eventChat && !handlersRef.current.isShownChat(eventChat)) return;
        handle(event as unknown as E);
      };

    const onStart = forShownChat<StartEvent>((e) => handlersRef.current.onStart(e));
    const onIntent = forShownChat<IntentEvent>((e) => handlersRef.current.onIntent(e));
    const onInterpretation = forShownChat<InterpretationEvent>((e) =>
      handlersRef.current.onInterpretation(e),
    );
    const onTables = forShownChat<TablesEvent>((e) => handlersRef.current.onTables(e));
    const onStep = forShownChat<StepEvent>((e) => handlersRef.current.onStep(e));
    const onSql = forShownChat<SqlEvent>((e) => handlersRef.current.onSql(e));
    const onResult = forShownChat<ResultEvent>((e) => handlersRef.current.onResult(e));
    const onVisualization = forShownChat<VisualizationEvent>((e) =>
      handlersRef.current.onVisualization(e),
    );
    const onNarrativeChunk = forShownChat<NarrativeChunkEvent>((e) =>
      handlersRef.current.onNarrativeChunk(e),
    );
    const onNarrative = forShownChat<NarrativeEvent>((e) =>
      handlersRef.current.onNarrative(e),
    );
    const onErrorEvt = forShownChat<ChatErrorEvent>((e) => handlersRef.current.onError(e));
    const onDone = forShownChat<DoneEvent>((e) => handlersRef.current.onDone(e));
    const onCancelled = forShownChat<CancelledEvent>((e) =>
      handlersRef.current.onCancelled(e),
    );
    const onExportReady = forShownChat<ExportReadyEvent>((e) =>
      handlersRef.current.onExportReady(e),
    );
    const onSchemaExploration = forShownChat<SchemaExplorationEvent>((e) =>
      handlersRef.current.onSchemaExploration(e),
    );

    const onConnect = () => {
      setConnected(true);
      setConnectError(null);
    };
    const onDisconnect = () => setConnected(false);
    const onConnectError = (err: Error) => {
      setConnected(false);
      setConnectError(err.message || "Could not connect to the chat server.");
      console.error("[InsightX] Socket.IO connect_error:", err);
    };

    socket.on("connect", onConnect);
    socket.on("disconnect", onDisconnect);
    socket.on("connect_error", onConnectError);
    socket.on("start", onStart);
    socket.on("intent", onIntent);
    socket.on("interpretation", onInterpretation);
    socket.on("tables", onTables);
    socket.on("step", onStep);
    socket.on("sql", onSql);
    socket.on("result", onResult);
    socket.on("visualization", onVisualization);
    socket.on("narrative_chunk", onNarrativeChunk);
    socket.on("narrative", onNarrative);
    socket.on("error", onErrorEvt);
    socket.on("done", onDone);
    socket.on("cancelled", onCancelled);
    socket.on("export_ready", onExportReady);
    socket.on("schema_exploration", onSchemaExploration);

    return () => {
      socket.off("connect", onConnect);
      socket.off("disconnect", onDisconnect);
      socket.off("connect_error", onConnectError);
      socket.off("start", onStart);
      socket.off("intent", onIntent);
      socket.off("interpretation", onInterpretation);
      socket.off("tables", onTables);
      socket.off("step", onStep);
      socket.off("sql", onSql);
      socket.off("result", onResult);
      socket.off("visualization", onVisualization);
      socket.off("narrative_chunk", onNarrativeChunk);
      socket.off("narrative", onNarrative);
      socket.off("error", onErrorEvt);
      socket.off("done", onDone);
      socket.off("cancelled", onCancelled);
      socket.off("export_ready", onExportReady);
      socket.off("schema_exploration", onSchemaExploration);
    };
  }, []);

  // M8 — glossaryTermIds: IDs of glossary terms attached via the composer's
  // "@" picker (see InsightChat's attachedGlossaryTerms state below).
  // Optional so any other future caller of this hook isn't forced to know
  // about glossary terms.
  const sendMessage = useCallback(
    (question: string, glossaryTermIds?: string[]) => {
      if (!conversationId) return;
      getSocket().emit("send_message", {
        conversation_id: conversationId,
        question,
        glossary_term_ids: glossaryTermIds ?? [],
      });
    },
    [conversationId],
  );

  const cancelMessage = useCallback(() => {
    if (!conversationId) return;
    getSocket().emit("cancel_message", { conversation_id: conversationId });
  }, [conversationId]);

  return { sendMessage, cancelMessage, connected, connectError };
}

// ---------------------------------------------------------------------------
// Main chat component
// ---------------------------------------------------------------------------

function InsightChat() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const chatIdParam = searchParams.get("chat");
  // When present, the page shows a saved insight (US 111864's viewer)
  // instead of the live chat interface — see the final return statement
  // below. Takes precedence over chatIdParam if somehow both are set.
  const insightIdParam = searchParams.get("insight");
  // Set by the Sidebar's "New" button. Only its PRESENCE matters — the value is
  // a timestamp whose sole job is to make the URL differ from the current one
  // so this component re-renders and the effect below runs.
  const newChatParam = searchParams.get("new");

  const [datasource, setDatasource] = useState<Datasource | null>(null);
  const [schema, setSchema] = useState<string>("");
  const [conversationId, setConversationId] = useState<string | null>(null);

  // Publish the active conversation to sessionStorage so the global
  // "Shared files" drawer (opened from the Topbar via AppShell, which
  // doesn't have direct access to this component's state) can scope its
  // artifact listing to the currently-open chat. Cleared on unmount so
  // navigating to another page doesn't leave a stale value that would
  // silently narrow an unrelated future drawer open.
  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      if (conversationId) {
        window.sessionStorage.setItem(
          "insightx.activeConversationId",
          conversationId,
        );
      } else {
        window.sessionStorage.removeItem("insightx.activeConversationId");
      }
      // Notify any drawer already open — sessionStorage doesn't fire the
      // 'storage' event on same-tab writes, so we dispatch a custom one.
      window.dispatchEvent(
        new CustomEvent("insightx:activeConversationChange"),
      );
    } catch {
      /* private-browsing / storage disabled — silently ignore, the drawer
         just falls back to the un-filtered listing */
    }
  }, [conversationId]);

  useEffect(() => {
    return () => {
      if (typeof window === "undefined") return;
      try {
        window.sessionStorage.removeItem("insightx.activeConversationId");
        window.dispatchEvent(
          new CustomEvent("insightx:activeConversationChange"),
        );
      } catch {
        /* ignore */
      }
    };
  }, []);
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  // ── The in-flight turn: STATE for rendering, a REF for socket handlers ─────
  //
  // onDone/onCancelled build the final message from what the turn accumulated,
  // so they have to READ it, and a socket handler cannot read React state
  // reliably: it holds the closure of the last committed render, while several
  // events routinely arrive before React renders again — back to back on a
  // fast turn, or together in one HTTP long-polling payload (engine.io decodes
  // a multi-packet poll in a synchronous loop).
  //
  // The ref used to be copied from state in a useEffect. That is NOT "always
  // current": a passive effect runs only after React has committed AND
  // painted, so a `done` arriving within a frame of the events before it still
  // read the old copy. Seen on @schema-exploration turns, whose
  // `schema_exploration`, `narrative` and `done` events leave the server
  // milliseconds apart: onDone found no answer and no narrative and pushed an
  // empty "0 rows · 0.00s" card, while a page refresh — which reads the
  // database — showed the right answer. (The same race earlier blanked the
  // narrative of ordinary answers.) A late effect could also overwrite a NEWER
  // value with an older one.
  //
  // So every write goes through the setters below, which update the ref
  // synchronously and then React state. Handlers run one at a time, so the ref
  // is current the moment any handler returns, whatever React has rendered.
  // The raw useState setters are deliberately not exposed under the usual names.
  //
  // The price of a synchronous ref: read it in the handler body, NEVER inside a
  // setState updater function. An updater can run later, during render, after
  // the same handler has already cleared the ref (see onDone).
  const [pendingTurn, setPendingTurnState] = useState<PendingTurn | null>(null);
  const pendingTurnRef = useRef<PendingTurn | null>(null);
  const setPendingTurn = useCallback(
    (next: SetStateAction<PendingTurn | null>) => {
      const value = typeof next === "function" ? next(pendingTurnRef.current) : next;
      pendingTurnRef.current = value;
      setPendingTurnState(value);
    },
    [],
  );
  const [indexing, setIndexing] = useState(false);
  const [streamingNarrative, setStreamingNarrativeState] = useState("");
  // Same write-through mirror as pendingTurnRef above: onCancelled keeps the
  // text that had already streamed, and onDone falls back to it when the final
  // `narrative` event never arrived. Always write via setStreamingNarrative.
  const streamingNarrativeRef = useRef("");
  const setStreamingNarrative = useCallback((next: SetStateAction<string>) => {
    const value =
      typeof next === "function" ? next(streamingNarrativeRef.current) : next;
    streamingNarrativeRef.current = value;
    setStreamingNarrativeState(value);
  }, []);
  const [isStreaming, setIsStreaming] = useState(false);
  // M8 — glossary terms attached to the NEXT message via the composer's "@"
  // picker. Cleared once the message is actually sent (see send() below) —
  // each message carries only the terms explicitly attached to it.
  const [attachedGlossaryTerms, setAttachedGlossaryTerms] = useState<
    GlossaryTerm[]
  >([]);
  const [showGlossaryPicker, setShowGlossaryPicker] = useState(false);
  // The attached terms' "@keyword" text is highlighted as a token inside the
  // composer (see the .composer-highlights layer in the render below).
  const composerMentionRe = useMemo(
    () => mentionRegex(attachedGlossaryTerms.map((t) => t.keyword)),
    [attachedGlossaryTerms],
  );
  // The highlight layer sits behind the textarea and must scroll with it.
  const highlightRef = useRef<HTMLDivElement>(null);
  // "Save as Insight" is now conversation-level (generates a whole-chat PDF
  // report), not per-turn — see component/insight/SaveInsightModal.tsx.
  const [showSaveInsightModal, setShowSaveInsightModal] = useState(false);
  // The question awaiting retry confirmation. Retry re-sends it as a NEW turn
  // (the original Q&A stays in the thread) — nothing is versioned or replaced.
  const [pendingRetry, setPendingRetry] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  // The backend always yields "done" after the graph finishes — even when it
  // finished by failing (e.g. a permission-denied block sets a terminal
  // error_message and routes straight to END). onError already pushes the
  // error bubble for that case; without this guard, onDone would ALSO push a
  // second, empty message right after it (blank narrative, blank SQL block).
  const hadErrorRef = useRef(false);

  // Revalidates the "Chat history" list in the persistent app Sidebar
  // (web/app/component/Sidebar.tsx) — it subscribes to the same SWR key.
  // Matcher, not a literal key: the sidebar's "Show more" grows the limit in
  // its own SWR key, so a hardcoded getConversations(20) here would refresh a
  // cache entry nobody is rendering and leave the visible list stale.
  const mutateConversations = useCallback(
    () => mutate(matchesConversationsList),
    [],
  );

  // Real, previously thumbs-up'd questions for the empty-state suggestion
  // cards below, scoped to the current datasource+schema — the key is
  // `null` (no fetch) until a datasource is picked, and SWR automatically
  // re-fetches whenever `datasource`/`schema` change (same pattern as
  // GlossaryMentionPicker's datasource-scoped fetch).
  const { data: suggestionsData } = useSWR<{
    items: { id: string; question: string }[];
  }>(datasource ? getNLQuerySuggestions(datasource.id, schema) : null, get);

  const { trigger: triggerCreateConversation } = useSWRMutation(
    postConversation,
    (url: string, { arg }: { arg: CreateConversationPayload }) =>
      post<ConversationSummary, CreateConversationPayload>(url, arg),
  );

  const { trigger: triggerIndexSchema } = useSWRMutation(
    "index-schema",
    (_key: string, { arg }: { arg: { dsId: string; schemaName: string } }) =>
      post(postIndexSchema(arg.dsId), { schema_name: arg.schemaName }),
  );
  const { trigger: triggerLoadConversation } = useSWRMutation(
    "load-conversation",
    (_key: string, { arg }: { arg: { id: string; limit?: number } }) =>
      get<ConversationDetail>(getConversation(arg.id, arg.limit)),
  );
  const { trigger: triggerLoadDatasources } = useSWRMutation(
    "load-datasources",
    () => get<{ data: Datasource[] }>(getDatasources),
  );
  const { trigger: triggerFeedback } = useSWRMutation(
    "nl-query-feedback",
    (
      _key: string,
      {
        arg,
      }: {
        arg: {
          dsId: string;
          queryId: string;
          isCorrect: boolean;
          detail?: FeedbackDetail;
        };
      },
    ) =>
      post(postNLQueryFeedback(arg.dsId, arg.queryId), {
        is_correct: arg.isCorrect,
        // Only a thumbs-down carries a reason; the API refuses them otherwise.
        ...(arg.detail && !arg.isCorrect
          ? { reasons: arg.detail.reasons, comment: arg.detail.comment }
          : {}),
      }),
  );

  // Scroll to bottom whenever messages or the in-flight turn changes.
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, [messages, pendingTurn, streamingNarrative]);

  // ── Socket event handlers ──────────────────────────────────────────────────

  // Monotonic token identifying the most recently REQUESTED conversation load.
  // A ref, not state: it must be readable synchronously inside the async
  // callbacks below without re-rendering or re-creating them.
  const loadSeqRef = useRef(0);
  // Which conversation late socket events may touch. Unlike conversationId it
  // moves the moment the user clicks, not when the new chat has loaded, so an
  // event arriving in between cannot land in the wrong transcript.
  const shownConversationRef = useRef<string | null>(null);
  // Assistant replies the last full load already put on screen, so a `done`
  // arriving just after that load does not append the same reply again.
  const loadedMessageIdsRef = useRef<Set<string>>(new Set());

  const { sendMessage, cancelMessage, connected, connectError } = useChatSocket(
    conversationId,
    {
      isShownChat: (id) => id === shownConversationRef.current,
      onStart: (e) => {
        hadErrorRef.current = false;
        setPendingTurn({ question: e.question, userMessageId: e.message_id });
        setStreamingNarrative("");
        setIsStreaming(false);
      },
      onIntent: (e) =>
        setPendingTurn((p) => (p ? { ...p, intent: e.intent } : p)),
      onInterpretation: (e) =>
        setPendingTurn((p) => (p ? { ...p, interpretation: e } : p)),
      onTables: (e) =>
        setPendingTurn((p) => (p ? { ...p, tables: e.tables } : p)),
      // U1 — append the step, ignoring a replayed seq after a reconnect so the
      // trace can't show the same node twice for one visit.
      onStep: (e) =>
        setPendingTurn((p) =>
          p
            ? {
                ...p,
                steps: (p.steps ?? []).some((s) => s.seq === e.seq)
                  ? p.steps
                  : [...(p.steps ?? []), e],
              }
            : p,
        ),
      onSql: (e) => setPendingTurn((p) => (p ? { ...p, sql: e.sql } : p)),
      onResult: (e) => setPendingTurn((p) => (p ? { ...p, result: e } : p)),
      onVisualization: (e) =>
        setPendingTurn((p) => (p ? { ...p, visualization: e } : p)),
      onExportReady: (e) =>
        setPendingTurn((p) => (p ? { ...p, exportArtifacts: e.artifacts } : p)),
      onSchemaExploration: (e) =>
        setPendingTurn((p) => (p ? { ...p, schemaExploration: e } : p)),
      onNarrativeChunk: (e) => {
        // Real streaming from backend — each chunk is plain prose text emitted
        // as the model generates it, so this is a straight append.
        setIsStreaming(true);
        setStreamingNarrative((prev) => prev + e.chunk);
      },
      onNarrative: (e) => {
        // Final complete narrative - stop streaming
        setPendingTurn((p) =>
          p ? { ...p, narrative: e.narrative, narrativeComplete: true } : p,
        );
        setStreamingNarrative(e.narrative);
        setIsStreaming(false);
      },
      onError: (e) => {
        hadErrorRef.current = true;
        // Snapshot BEFORE any setter — see onDone for why.
        const turn = pendingTurnRef.current;
        setMessages((m) => [
          ...m,
          {
            role: "assistant",
            text: "",
            error: e.message,
            interpretation: turn?.interpretation ?? null,
          },
        ]);
        setPendingTurn(null);
        setStreamingNarrative("");
        setIsStreaming(false);
      },
      onCancelled: () => {
        // Same double-push guard as onError/onDone — see hadErrorRef's
        // declaration. Persist whatever partial text had already streamed
        // (matches what run_message_pipeline() saves server-side).
        hadErrorRef.current = true;
        // Snapshot BEFORE any setter — see onDone for why.
        const turn = pendingTurnRef.current;
        const streamed = streamingNarrativeRef.current;
        setMessages((m) => [
          ...m,
          {
            role: "assistant",
            text: streamed || turn?.narrative || "",
            cancelled: true,
            interpretation: turn?.interpretation ?? null,
          },
        ]);
        setPendingTurn(null);
        setStreamingNarrative("");
        setIsStreaming(false);
        mutateConversations();
      },
      onDone: (e) => {
        // onError already pushed the bubble for this turn — don't push a
        // second, empty one on top of it. See hadErrorRef's declaration.
        if (hadErrorRef.current) {
          setPendingTurn(null);
          setStreamingNarrative("");
          setIsStreaming(false);
          mutateConversations();
          return;
        }
        // Safety net: the server says the turn is done, but this tab never got
        // the ANSWER. Every turn that ends without an error ends with a
        // narrative (result_analyzer, chat_node, previous_result and the
        // chart-only re-render all write one) or, for @schema-exploration, a
        // structured answer — so a missing narrative means events were lost on
        // the way here, not that there is no answer. Rendering what DID arrive
        // showed an empty "0 rows · 0.00s" card while a page refresh showed the
        // real answer. (The old check required that NOTHING arrived; any stray
        // event — e.g. an empty `result` — defeated it.)
        //
        // The socket is a notification hint, the database is the record (see
        // the reconnect reconciliation below), so read the persisted message
        // by the id `done` carries — exactly what a page refresh would show.
        const turn = pendingTurnRef.current;
        const finalNarrative = turn?.narrative || streamingNarrativeRef.current;
        const answerMissing = !turn?.narrative && !turn?.schemaExploration;
        const shownChat = shownConversationRef.current;
        if (answerMissing && shownChat) {
          // Drop the reply if the user switched conversations meanwhile, or
          // it would be appended to the wrong thread (same guard as loadConversation).
          const seq = loadSeqRef.current;
          const liveSteps = turn?.steps;
          const liveArtifacts = turn?.exportArtifacts;
          const alreadyShown = !!e.message_id && loadedMessageIdsRef.current.has(e.message_id);
          (alreadyShown
            ? Promise.resolve(null)
            : triggerLoadConversation({ id: shownChat, limit: 5 })
          )
            .then((detail) => {
              if (alreadyShown || loadSeqRef.current !== seq) return;
              // By id when `done` carried one; otherwise the newest assistant
              // reply, which is this turn's (the run is single-flight per
              // conversation — see socket_handlers._claim_run).
              const stored = e.message_id
                ? detail?.messages.find((m) => m.id === e.message_id)
                : [...(detail?.messages ?? [])].reverse().find((m) => m.role === "assistant");
              const local = stored ? chatMessageToLocal(stored) : null;
              // Download links arrive only on the socket, so keep them too.
              if (local?.queryResult && liveArtifacts?.length) {
                local.queryResult.exportArtifacts = liveArtifacts;
              }
              setMessages((m) => [
                ...m,
                local
                  ? // Keep the live reasoning trace — it is not persisted.
                    { ...local, steps: liveSteps, interpretation: local.interpretation ?? turn?.interpretation ?? null }
                  : {
                      role: "assistant",
                      text: "",
                      error: "The answer could not be displayed. Reopen this conversation to see it.",
                    },
              ]);
            })
            .catch((err) => {
              console.error("[InsightX] Could not load the finished turn:", err);
              if (loadSeqRef.current !== seq) return;
              setMessages((m) => [
                ...m,
                {
                  role: "assistant",
                  text: "",
                  error: "The answer could not be displayed. Reopen this conversation to see it.",
                },
              ]);
            });
          setPendingTurn(null);
          setStreamingNarrative("");
          setIsStreaming(false);
          mutateConversations();
          return;
        }
        // @schema-exploration: a structured answer, no query result.
        //
        // From here on, build the message from `turn` (captured above), NEVER
        // from pendingTurnRef inside the setMessages updater. React may run an
        // updater later, during render, and by then the setPendingTurn(null)
        // just below has already emptied the ref. Every field then read as
        // missing: an empty "0 rows · 0.00s" card with no SQL, while the
        // database held the full answer, so a page refresh showed it.
        const schemaExploration = turn?.schemaExploration;
        if (schemaExploration) {
          setMessages((m) => [
            ...m,
            {
              role: "assistant",
              text: finalNarrative,
              interpretation: turn?.interpretation ?? null,
              steps: turn?.steps,
              schemaExploration,
            },
          ]);
          setPendingTurn(null);
          setStreamingNarrative("");
          setIsStreaming(false);
          mutateConversations();
          return;
        }
        setMessages((m) => [
          ...m,
          {
            role: "assistant",
            text: finalNarrative,
            interpretation: turn?.interpretation ?? null,
            // U1 — keep the trace with the message so it stays inspectable
            // after the turn finishes (audit trail, not just a progress bar).
            steps: turn?.steps,
            queryResult: {
              query_id: e.query_id,
              question: turn?.question ?? "",
              sql: turn?.sql ?? "",
              columns: turn?.result?.columns ?? [],
              rows: turn?.result?.rows ?? [],
              row_count: turn?.result?.row_count ?? 0,
              exec_ms: turn?.result?.exec_ms ?? 0,
              narrative: finalNarrative,
              tables_used: turn?.tables ?? [],
              model_used: null,
              visualization: turn?.visualization ?? null,
              exportArtifacts: turn?.exportArtifacts ?? [],
            },
          },
        ]);
        setPendingTurn(null);
        setStreamingNarrative("");
        setIsStreaming(false);
        mutateConversations();
      },
    },
  );

  // ── Source selection → index schema + create conversation ─────────────────

  // Every path that leaves a conversation: late socket events no longer belong
  // here, and any fetch still in flight for the old chat must be dropped.
  const forgetShownConversation = useCallback(() => {
    loadSeqRef.current += 1;
    shownConversationRef.current = null;
    loadedMessageIdsRef.current = new Set();
  }, []);

  const handleSourceSelect = useCallback(
    async (ds: Datasource, schemaName: string) => {
      forgetShownConversation();
      setDatasource(ds);
      setSchema(schemaName);
      setMessages([]);
      setConversationId(null);
      setPendingTurn(null);

      // Genuinely fire-and-forget now. This comment used to say so while the
      // call was awaited, which blocked conversation creation for the whole
      // index — ~13s on a 29-table schema, every time a source was picked,
      // before the user could type anything.
      //
      // Not awaiting is safe because the server no longer depends on this: the
      // graph's context_loader calls ensure_index_fresh on every question, so
      // a question asked before this settles is still answered against a
      // correct index. This is a WARM-UP, not the guarantee — it exists so the
      // first question doesn't pay for indexing, and it is cheap now that
      // indexing skips unchanged tables.
      setIndexing(true);
      void triggerIndexSchema({ dsId: ds.id, schemaName })
        .catch((e) => {
          console.warn("[InsightX] Schema indexing failed:", e);
        })
        .finally(() => {
          setIndexing(false);
        });

      try {
        const conv = await triggerCreateConversation({
          datasource_id: ds.id,
          schema_name: schemaName,
        });
        shownConversationRef.current = conv.id;
        setConversationId(conv.id);
        mutateConversations();
        // Reflect the new conversation in the URL so the Sidebar's "Chat
        // history" list highlights it and back/forward navigation works.
        router.push(`/insight?chat=${conv.id}`);
      } catch (e) {
        console.error("[InsightX] Failed to create conversation:", e);
      }
    },
    [
      triggerIndexSchema,
      triggerCreateConversation,
      mutateConversations,
      router,
      setPendingTurn,
      forgetShownConversation,
    ],
  );

  // ── Resume a past conversation (selected via the Sidebar's ?chat= link) ────

  const loadConversation = useCallback(
    async (id: string) => {
      // Claim this load. Any load started earlier is now stale by definition.
      const seq = ++loadSeqRef.current;
      shownConversationRef.current = id;
      loadedMessageIdsRef.current = new Set();
      setPendingTurn(null);
      try {
        const [detail, dsList] = await Promise.all([
          triggerLoadConversation({ id }),
          triggerLoadDatasources(),
        ]);
        if (!detail || !dsList) return;

        // DROP a response that lost the race. Both triggers are keyed on
        // constant SWR strings ("load-conversation"), so SWR neither dedupes
        // nor cancels per-conversation, and nothing else here checked that the
        // resolved detail still matched what the user is looking at. Clicking
        // conversation A (slow) then B (fast) meant A's response landed last
        // and overwrote B's messages, datasource and conversationId — the URL
        // and sidebar highlight said B while the transcript was A, and the
        // next message was posted into A. Because the effect that calls this
        // depends only on [chatIdParam], re-clicking B did nothing, so the
        // desync was permanent until a reload.
        if (seq !== loadSeqRef.current) return;

        const ds =
          dsList.data.find((d) => d.id === detail.datasource_id) ?? null;
        setDatasource(ds);
        setSchema(detail.schema_name);
        setConversationId(detail.id);
        setMessages(detail.messages.map(chatMessageToLocal));
        loadedMessageIdsRef.current = new Set(detail.messages.map((m) => m.id));
        // The conversation's datasource is gone or outside this user's access.
        // Without this the page silently falls back to the "Pick a Datasource"
        // screen (it renders on `!datasource`), which reads as though the
        // conversation itself had been deleted.
        if (!ds) {
          toast.error(
            "This conversation's data source is no longer available to you. " +
              "Its history is shown, but you cannot ask new questions in it.",
          );
        }
      } catch (e) {
        console.error("[InsightX] Failed to load conversation:", e);
      }
    },
    [triggerLoadConversation, triggerLoadDatasources, setPendingTurn],
  );

  // ── Reconnect reconciliation ─────────────────────────────────────────────────
  // The socket is a notification hint, not the source of truth — the pipeline
  // keeps running and commits its result to the database even if THIS specific
  // connection drops mid-turn (see socket_handlers.py's independent asyncio.Task).
  // A drop just means the "narrative"/"done" events were emitted into a room
  // nobody was listening in anymore. So: whenever we transition from
  // disconnected back to connected while a turn is still stranded pending,
  // check the database (the durable record) instead of trusting the stream
  // to have delivered everything.
  //
  // Only fetches the last few messages (?limit=5), not the whole thread —
  // reconciliation only ever needs to know whether ONE stranded turn
  // resolved, so re-downloading a potentially long conversation every time
  // would be pure waste. The fetched tail is MERGED (appended) into local
  // state, never used to replace it — unlike loadConversation() above, which
  // intentionally does a full replace because it's loading a conversation
  // fresh, not patching one already on screen.
  const wasConnectedRef = useRef(false);
  useEffect(() => {
    const justReconnected = connected && !wasConnectedRef.current;
    wasConnectedRef.current = connected;
    if (!justReconnected || !pendingTurn || !conversationId) return;

    const question = pendingTurn.question;
    console.warn(
      "[InsightX] Reconnected mid-turn — checking whether it resolved.",
    );

    const seq = loadSeqRef.current;
    triggerLoadConversation({ id: conversationId, limit: 5 })
      .then((detail) => {
        if (!detail || loadSeqRef.current !== seq) return;
        const resolved = findResolvedReply(
          detail.messages,
          question,
          pendingTurn.userMessageId,
        );
        if (!resolved) return; // pipeline may still be running — leave pendingTurn as-is
        setMessages((m) => [...m, chatMessageToLocal(resolved)]);
        setPendingTurn(null);
      })
      .catch((e) =>
        console.error("[InsightX] Reconciliation fetch failed:", e),
      );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connected, pendingTurn, conversationId]);

  // ── Stall timeout ─────────────────────────────────────────────────────────────
  // Belt-and-braces for the case where nothing ever drops (so reconnect
  // reconciliation above never fires) but the pipeline is just taking too
  // long — never let "pending" mean "forever." Resets on every stage update
  // (start/intent/tables/sql/result/narrative all replace pendingTurn with a
  // new object), so a slow-but-progressing turn — e.g. 2-3 syntax-retry
  // cycles — isn't punished, only genuine silence is.
  useEffect(() => {
    if (!pendingTurn) return;
    const timer = setTimeout(() => {
      setMessages((m) => [
        ...m,
        {
          role: "assistant",
          text: "",
          error:
            "This is taking longer than expected. The result may still complete in the " +
            "background — reopen this conversation in a moment to check.",
        },
      ]);
      setPendingTurn(null);
    }, 180_000);
    return () => clearTimeout(timer);
  }, [pendingTurn, setPendingTurn]);

  const handleNewConversation = useCallback(() => {
    forgetShownConversation();
    setDatasource(null);
    setSchema("");
    setConversationId(null);
    setMessages([]);
    setPendingTurn(null);
    router.push("/insight");
  }, [router, setPendingTurn, forgetShownConversation]);

  // The app Sidebar's "Chat history" links / "New" button drive navigation
  // via the ?chat= query param — react to it here rather than owning a
  // second, duplicate conversation list inside this page.
  useEffect(() => {
    if (newChatParam) {
      // Explicit "start a new chat" request from the Sidebar. Reset
      // unconditionally — unlike the branch below this must fire even when
      // conversationId is already null, because the user may have picked a
      // datasource and typed without a conversation existing yet.
      forgetShownConversation();
      setDatasource(null);
      setSchema("");
      setConversationId(null);
      setMessages([]);
      setPendingTurn(null);
      // replace(), not push(): the nonce is an internal signal, not a location
      // worth putting in the back-stack.
      router.replace("/insight");
      return;
    }
    if (chatIdParam) {
      if (chatIdParam !== conversationId) loadConversation(chatIdParam);
    } else if (conversationId !== null) {
      forgetShownConversation();
      setDatasource(null);
      setSchema("");
      setConversationId(null);
      setMessages([]);
      setPendingTurn(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatIdParam, newChatParam]);

  // ── Send a message ──────────────────────────────────────────────────────────

  const send = useCallback(
    (text?: string) => {
      const q = (text ?? input).trim();
      if (!q || pendingTurn || !datasource || !schema || !conversationId)
        return;

      if (!connected) {
        // Otherwise this looks exactly like a message that silently vanished.
        setMessages((m) => [
          ...m,
          { role: "user", text: q },
          {
            role: "assistant",
            text: "",
            error:
              "Not connected to the chat server — check your connection and try again.",
          },
        ]);
        setInput("");
        if (taRef.current) taRef.current.style.height = "auto";
        return;
      }

      setMessages((m) => [
        ...m,
        { role: "user", text: q, mentions: attachedGlossaryTerms.map((t) => t.keyword) },
      ]);
      setInput("");
      if (taRef.current) taRef.current.style.height = "auto";
      sendMessage(
        q,
        // Built-in entries (e.g. @schema-exploration) are modes, not
        // definitions — never sent as term ids; the token in the text is
        // what the backend reads. handleAttachGlossaryTerm already keeps
        // them out of the chips; this is the belt to that brace.
        attachedGlossaryTerms.filter((t) => !t.is_builtin).map((t) => t.id),
      );
      setAttachedGlossaryTerms([]);
    },
    [
      input,
      pendingTurn,
      datasource,
      schema,
      conversationId,
      connected,
      sendMessage,
      attachedGlossaryTerms,
    ],
  );

  const handleKey = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  const handleChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const value = e.target.value;
    // M8 — typing "@" opens the same picker the button does. Only triggers
    // when "@" is the character that was JUST typed at the end of the
    // input (value grew by one and now ends with "@"), not when "@"
    // appears elsewhere already in the text (e.g. loaded from a draft) —
    // a simple, good-enough heuristic for "the person just pressed @"
    // without needing full cursor-position tracking on a plain textarea.
    //
    // KEEP the "@" character in the input (this used to strip it) so the
    // reviewer can continue typing after the "@" without the character
    // disappearing on them. The picker still opens; selecting a term
    // will insert the term text after the "@" (see handleAttachGlossaryTerm).
    setInput(value);
    if (value.length === input.length + 1 && value.endsWith("@")) {
      setShowGlossaryPicker(true);
    }
    e.target.style.height = "auto";
    e.target.style.height = Math.min(e.target.scrollHeight, 160) + "px";
  };

  const handleFeedback = async (
    queryId: string,
    isCorrect: boolean,
    detail?: FeedbackDetail,
  ) => {
    if (!datasource) return;
    // Deliberately RETHROWS. This used to swallow the error into a
    // console.warn, which — combined with the card setting its "Marked as
    // correct" label before awaiting — meant a failed rating looked identical
    // to a successful one. The card now awaits this and only shows the label
    // if it resolves, so the rejection has to reach it.
    try {
      await triggerFeedback({ dsId: datasource.id, queryId, isCorrect, detail });
    } catch (e) {
      console.warn("[InsightX] Feedback failed:", e);
      toast.error("Could not save your rating. Please try again.");
      throw e;
    }
  };

  /**
   * The NL question that produced the assistant turn at index `i`.
   *
   * NLQueryResponse carries its own `question`, but chatMessageToLocal() sets
   * it to "" for anything loaded from history (the DB stores the question on
   * the PRECEDING user row, not on the assistant row), so fall back to
   * pairing with that row. Returns "" when unresolvable — callers hide the
   * retry affordance in that case rather than re-running an empty question.
   */
  const questionForTurn = (i: number, qr?: NLQueryResponse): string =>
    qr?.question ||
    (messages[i - 1]?.role === "user" ? messages[i - 1].text : "");

  // The interpretation of user message i lives on the assistant reply that
  // follows it — or, for the newest question, on the in-flight turn.
  const interpretationForUserTurn = (
    i: number,
  ): RequestInterpretation | null | undefined => {
    const next = messages[i + 1];
    if (next?.role === "assistant") return next.interpretation;
    return i === messages.length - 1 ? pendingTurn?.interpretation : undefined;
  };

  // M8 — attach/remove a glossary term for the NEXT message being composed.
  const handleAttachGlossaryTerm = (term: GlossaryTerm) => {
    // A built-in entry (the @schema-exploration mode switch) is not a term
    // definition to inject into the prompt: it gets NO chip and its id is
    // never sent — only the inline "@keyword" text below, which is exactly
    // what the backend's deterministic token check reads.
    if (!term.is_builtin) {
      setAttachedGlossaryTerms((prev) =>
        prev.some((t) => t.id === term.id) ? prev : [...prev, term],
      );
    }
    setShowGlossaryPicker(false);

    // Also insert the term keyword INLINE at the caret position — so the
    // reviewer sees "@ChannelCode " sitting in the composer alongside
    // the chip above. Two placement strategies depending on how the
    // picker was opened:
    //   1. Opened by typing "@" (input ends with an unresolved "@") →
    //      replace that trailing "@" with "@keyword " so we don't end
    //      up with "@@keyword".
    //   2. Opened via the "@" toolbar button (no unresolved "@") →
    //      append "@keyword " at the cursor.
    // "keyword" here is the raw term id-like short form (e.g. `NPL`,
    // `CASA`) — matching the pill chip's own label so the two visibly
    // refer to the same thing.
    setInput((prev) => {
      const insertion = `@${term.keyword} `;
      if (prev.endsWith("@")) {
        return prev.slice(0, -1) + insertion;
      }
      return prev + (prev && !prev.endsWith(" ") ? " " : "") + insertion;
    });

    // The picker's own search input steals focus while open (see
    // GlossaryMentionPicker) — return it to the composer so typing
    // continues naturally, whether the picker was opened via the button or
    // by typing "@". Defer to next tick so the caret lands at the end of
    // the newly-inserted text rather than at whatever position the
    // browser's default focus restoration picked.
    setTimeout(() => {
      const ta = taRef.current;
      if (!ta) return;
      ta.focus();
      const end = ta.value.length;
      try {
        ta.setSelectionRange(end, end);
      } catch {
        /* IE-era browsers only — ignore */
      }
    }, 0);
  };
  const handleRemoveGlossaryTerm = (termId: string) => {
    setAttachedGlossaryTerms((prev) => prev.filter((t) => t.id !== termId));
  };

  // ── Render ────────────────────────────────────────────────────────────────

  const mainContent =
    !datasource || !schema ? (
      <div className="insight-page">
        <div className="chat-scroll" ref={scrollRef}>
          <SourceSelector onSelect={handleSourceSelect} />
        </div>
        <div
          className="composer-wrap"
          style={{ opacity: 0.4, pointerEvents: "none" }}
        >
          <div className="composer">
            <div className="composer-box">
              <textarea
                rows={1}
                placeholder="Select a data source first…"
                disabled
              />
              <div className="composer-bar">
                <button className="source-chip" disabled>
                  <span className="dot-g" /> Select a data source
                  <Icon name="chevronD" />
                </button>
              </div>
            </div>
            <p className="composer-hint">
              InsightX reads your annotated schema &amp; glossary. Always verify
              figures before reporting.
            </p>
          </div>
        </div>
      </div>
    ) : (
      (() => {
        const empty = messages.length === 0 && !pendingTurn;
        const suggestions = suggestionsData?.items.length
          ? suggestionsData.items.map((s) => ({
              icon: "history",
              text: s.question,
            }))
          : [
              {
                icon: "chart",
                text: "Show total deposits by branch this month",
              },
              { icon: "table", text: "List top 10 customers by loan balance" },
              {
                icon: "coins",
                text: "What are the NPL ratios by sector this quarter?",
              },
              {
                icon: "trend",
                text: "Show me monthly transaction volume for the last 6 months",
              },
            ];
        return (
          <div className="insight-page">
            <div className="chat-scroll" ref={scrollRef}>
              {empty ? (
                <div className="chat-empty fade-up">
                  <div className="hi">
                    <div className="spark">
                      <Icon name="sparkle" size={22} />
                    </div>
                    <div>
                      <h2>Ask your data</h2>
                      {indexing && (
                        <p
                          style={{
                            fontSize: 13,
                            color: "var(--text-faint)",
                            marginTop: 4,
                          }}
                        >
                          Indexing schema <strong>{schema}</strong>…
                          <span className="dots">
                            <i />
                            <i />
                            <i />
                          </span>
                        </p>
                      )}
                    </div>
                  </div>
                  <p className="lead">
                    Query <strong>{datasource.name}</strong> /{" "}
                    <code>{schema}</code> in plain language. InsightX writes the
                    SQL, runs it, and explains the result.
                  </p>
                  <div className="suggest-grid">
                    {suggestions.map((s, i) => (
                      <button
                        className="suggest-card"
                        key={i}
                        onClick={() => send(s.text)}
                      >
                        <span className="si">
                          <Icon name={s.icon as never} />
                        </span>
                        {s.text}
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                <div className="chat-col">
                  {messages.map((m, i) =>
                    m.role === "user" ? (
                      <div className="msg-user fade-up" key={i}>
                        <div className="bubble">
                          {/* Glossary mentions keep their token look after sending. */}
                          {renderMentions(
                            m.text,
                            m.mentions ? mentionRegex(m.mentions) : ANY_MENTION_RE,
                          )}
                        </div>
                        <InterpretationNote
                          interpretation={interpretationForUserTurn(i)}
                        />
                      </div>
                    ) : (
                      <div className="msg-assistant" key={i}>
                        <div className="msg-avatar">
                          <Icon name="sparkle" size={17} />
                        </div>
                        {m.cancelled ? (
                          <div className="insight-body fade-up">
                            {m.text && (
                              <div
                                className="insight-narrative"
                                style={{ lineHeight: 1.65, marginBottom: 8 }}
                              >
                                {renderMarkdown(m.text)}
                              </div>
                            )}
                            <div
                              style={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 6,
                                color: "var(--text-faint)",
                                background: "var(--surface-2)",
                                padding: "5px 11px",
                                borderRadius: 99,
                                fontSize: 12,
                              }}
                            >
                              <Icon name="stop" size={11} />
                              Stopped
                            </div>
                            <RetryButton
                              question={questionForTurn(i)}
                              disabled={!!pendingTurn}
                              onRetry={setPendingRetry}
                            />
                          </div>
                        ) : m.error ? (
                          <div className="insight-body fade-up">
                            {/* ErrorNotice shows only the readable message
                                (older persisted turns may still hold a raw
                                provider dump) and wraps on narrow screens. */}
                            <ErrorNotice error={m.error} />
                            <RetryButton
                              question={questionForTurn(i)}
                              disabled={!!pendingTurn}
                              onRetry={setPendingRetry}
                            />
                          </div>
                        ) : m.schemaExploration ? (
                          /* @schema-exploration — typed cards, not prose;
                             checked before queryResult, which such a turn
                             never carries. */
                          <SchemaExplorationCard data={m.schemaExploration} />
                        ) : m.queryResult ? (
                          <QueryResultCard
                            result={m.queryResult}
                            onFeedback={handleFeedback}
                            question={questionForTurn(i, m.queryResult)}
                            conversationId={conversationId}
                            datasourceId={datasource?.id ?? ""}
                            onRetry={setPendingRetry}
                            retryDisabled={!!pendingTurn}
                          />
                        ) : (
                          <div className="insight-narrative fade-up">
                            {renderMarkdown(m.text)}
                          </div>
                        )}
                      </div>
                    ),
                  )}
                  {pendingTurn && (
                    <div className="msg-assistant fade-in">
                      {/* `is-thinking` only inside {pendingTurn && ...}, so its
                          presence already means the turn is in flight — the same
                          reasoning as `running` on ReasoningTrace below. Binding
                          it to `isStreaming` would be wrong: that flips true only
                          once narrative TOKENS arrive, which is after SQL
                          generation, so the avatar would sit still through the
                          slowest part of the turn — exactly when it should look
                          alive. Completed messages above use a bare .msg-avatar
                          and never animate. */}
                      <div className="msg-avatar is-thinking">
                        <Icon name="sparkle" size={17} />
                      </div>
                      {streamingNarrative ? (
                        <div className={isStreaming ? "ai-border-wrapper" : ""}>
                          <div
                            className="insight-narrative"
                            style={{ lineHeight: "1.65" }}
                          >
                            {renderMarkdown(streamingNarrative)}
                            {isStreaming && (
                              <span
                                style={{
                                  marginLeft: 3,
                                  animation: "blink 1s infinite",
                                  fontWeight: "bold",
                                  color: "var(--accent-text)",
                                  fontSize: "16px",
                                }}
                              >
                                ▊
                              </span>
                            )}
                          </div>
                        </div>
                      ) : (
                        <div style={{ minWidth: 0, flex: 1 }}>
                          {/* U1 — live reasoning trace. Rendered INSIDE this
                              single block, not as another child of
                              .msg-assistant: that flex row is avatar + body,
                              and adding a third child collapsed the body into
                              a narrow column. */}
                          {pendingTurn.steps && pendingTurn.steps.length > 0 ? (
                            <ReasoningTrace
                              steps={pendingTurn.steps}
                              /* Always `running` here: this block renders only
                                 inside {pendingTurn && ...}, so its presence
                                 already means the turn is in flight. Binding
                                 this to `isStreaming` was wrong — that only
                                 flips true once NARRATIVE tokens start
                                 arriving, which is after SQL generation, so
                                 the trace sat static with no dots during the
                                 slowest part of the turn. */
                              running
                            />
                          ) : (
                            <div className="thinking">
                              {pendingStageLabel(pendingTurn)}
                              <span className="dots">
                                <i />
                                <i />
                                <i />
                              </span>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Composer */}
            <div className="composer-wrap">
              <div className="composer">
                {/* @schema-exploration mode indicator — shown the moment the
                    token is in the text, so the person knows before sending
                    that this message will be answered from metadata only. */}
                {SCHEMA_EXPLORATION_TOKEN_RE.test(input) && (
                  <div style={{ marginBottom: 8 }}>
                    <SchemaOnlyIndicator compact />
                  </div>
                )}
                {/* M8 — attached glossary terms show as removable chips just
                    above the input, since selecting one attaches a REFERENCE
                    (not inline text) — see GlossaryMentionPicker's docstring
                    for why this isn't an inline "@"-while-typing autocomplete. */}
                {attachedGlossaryTerms.length > 0 && (
                  <div
                    className="row"
                    style={{ gap: 6, flexWrap: "wrap", marginBottom: 8 }}
                  >
                    {attachedGlossaryTerms.map((term) => (
                      <span
                        key={term.id}
                        className="pill pill-blue"
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 5,
                        }}
                      >
                        <Icon name="at" size={10} />
                        {term.keyword}
                        <button
                          onClick={() => handleRemoveGlossaryTerm(term.id)}
                          title="Remove reference"
                          style={{
                            background: "none",
                            border: "none",
                            cursor: "pointer",
                            padding: 0,
                            display: "inline-flex",
                            color: "inherit",
                          }}
                        >
                          <Icon name="x" size={10} />
                        </button>
                      </span>
                    ))}
                  </div>
                )}
                <div
                  className={pendingTurn ? "ai-border-wrapper" : undefined}
                  style={{ position: "relative" }}
                >
                  {showGlossaryPicker && (
                    <GlossaryMentionPicker
                      datasourceId={datasource.id}
                      excludeIds={attachedGlossaryTerms.map((t) => t.id)}
                      onSelect={handleAttachGlossaryTerm}
                      onClose={() => setShowGlossaryPicker(false)}
                    />
                  )}
                  <div className="composer-box">
                    {/* A textarea cannot style part of its text, so selected
                        glossary terms are drawn as tokens by a layer BEHIND
                        it: same font, padding and wrapping, transparent text,
                        a coloured background under each "@keyword". The
                        textarea itself is transparent and still owns typing,
                        caret and selection. The trailing zero-width space
                        keeps a final newline's height in step with the
                        textarea's. */}
                    <div className="composer-input">
                      <div
                        className="composer-highlights"
                        ref={highlightRef}
                        aria-hidden="true"
                      >
                        {renderMentions(input, composerMentionRe)}
                        {"\u200b"}
                      </div>
                      <textarea
                        ref={taRef}
                        value={input}
                        onChange={handleChange}
                        onKeyDown={handleKey}
                        onScroll={(e) => {
                          if (highlightRef.current)
                            highlightRef.current.scrollTop = e.currentTarget.scrollTop;
                        }}
                        rows={1}
                        placeholder={`Ask about ${datasource.name} / ${schema}…`}
                        disabled={!!pendingTurn}
                      />
                    </div>
                    <div className="composer-bar">
                      {/* M8 — reference a glossary term for this message */}
                      <button
                        className="icon-btn"
                        onClick={(e) => {
                          e.stopPropagation();   // see the chart popup trigger
                          setShowGlossaryPicker((s) => !s);
                        }}
                        title="Reference a glossary term"
                        disabled={!!pendingTurn}
                      >
                        <Icon name="at" size={16} />
                      </button>
                      {/* Generates a whole-conversation PDF report — see
                          component/insight/SaveInsightModal.tsx. Disabled
                          until there's at least one completed turn to
                          report on. */}
                      <button
                        className="btn btn-subtle btn-sm"
                        onClick={() => setShowSaveInsightModal(true)}
                        title="Generate a report for this whole conversation"
                        disabled={messages.length === 0 || !!pendingTurn}
                      >
                        <Icon name="star" size={13} /> Save as Insight
                      </button>
                      {/* Functional source chip */}
                      <button
                        className="source-chip"
                        onClick={handleNewConversation}
                        title="Change data source"
                      >
                        <span className="dot-g" />
                        {datasource.name} · {schema}
                        <Icon name="chevronD" />
                      </button>
                      {pendingTurn ? (
                        <button
                          className="composer-send composer-stop"
                          onClick={() => cancelMessage()}
                          title="Stop generating"
                        >
                          <Icon name="stop" size={15} />
                        </button>
                      ) : (
                        <button
                          className="composer-send"
                          disabled={!input.trim()}
                          onClick={() => send()}
                        >
                          <Icon name="send" size={17} />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
                <p className="composer-hint">
                  InsightX reads your annotated schema &amp; glossary. Always
                  verify figures before reporting.
                </p>
              </div>
            </div>
            {showSaveInsightModal && conversationId && (
              <SaveInsightModal
                conversationId={conversationId}
                defaultTitle={`${datasource.name} — ${new Date().toLocaleDateString()}`}
                onClose={() => setShowSaveInsightModal(false)}
                onSaved={() => mutate(matchesInsightsList)}
              />
            )}
            {/* variant="primary": re-running a query is additive, not
                destructive — it also puts initial focus on Confirm so Enter
                proceeds, and swaps the modal's alert icon for an info one. */}
            {pendingRetry && (
              <ConfirmModal
                title="Retry this query"
                message={
                  <>
                    <strong>{pendingRetry}</strong> will be run again as a new
                    message. The existing answer stays in this conversation,
                    and results may differ from the first run.
                  </>
                }
                confirmLabel="Retry"
                variant="primary"
                onConfirm={() => {
                  const q = pendingRetry;
                  setPendingRetry(null);
                  send(q);
                }}
                onCancel={() => setPendingRetry(null)}
              />
            )}
          </div>
        );
      })()
    );

  return (
    <>
      {insightIdParam ? (
        <InsightViewer
          insightId={insightIdParam}
          onClose={() => router.push("/insight")}
          onDeleted={() => mutate(matchesInsightsList)}
        />
      ) : (
        <>
          {!connected && (
            <div
              style={{
                padding: "8px 16px",
                fontSize: 12,
                textAlign: "center",
                // Warning, not danger: this is a transient "still connecting /
                // reconnecting" state the socket recovers from on its own.
                background: "var(--warn-soft)",
                color: "var(--warn)",
              }}
            >
              ⚠ {connectError ? toErrorMessage(connectError) : "Connecting to the chat server…"}
            </div>
          )}
          {mainContent}
        </>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Page export
// ---------------------------------------------------------------------------

export default function InsightPage() {
  return (
    <Suspense
      fallback={
        <div className="insight-page">
          <div className="chat-scroll" />
        </div>
      }
    >
      <InsightChat />
    </Suspense>
  );
}
