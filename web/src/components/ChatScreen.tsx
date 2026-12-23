import { useEffect, useRef, useState, type FormEvent } from "react";
import { getChatState, streamChat } from "../api";
import type { Cart, ChatMessage, ConfirmCard, Order, ToolCallTrace } from "../types";
import CartPanel from "./CartPanel";

interface ChatScreenProps {
  cart: Cart;
  onCartChange: (cart: Cart) => void;
}

const QUICK_REPLIES = ["Make it two", "Less spicy", "My usual"] as const;

type SpeechRecognitionLike = {
  lang: string;
  interimResults: boolean;
  onresult: ((ev: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
};

function getSpeechConstructor(): (new () => SpeechRecognitionLike) | null {
  const w = window as unknown as {
    SpeechRecognition?: new () => SpeechRecognitionLike;
    webkitSpeechRecognition?: new () => SpeechRecognitionLike;
  };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

function summarizeToolBadges(calls: ToolCallTrace[] | undefined): string[] {
  if (!calls || calls.length === 0) return [];
  const badges: string[] = [];
  for (const c of calls) {
    const res = c.result;
    if (!res) continue;
    if (res.ok === false && typeof res.error_code === "string") {
      badges.push(`Blocked: ${res.error_code.toLowerCase().replace(/_/g, " ")}`);
    } else if (
      c.name === "search_restaurants" &&
      Array.isArray(res.restaurants) &&
      res.restaurants.length === 0
    ) {
      badges.push("No exact matches — showing safe alternatives");
    }
  }
  return Array.from(new Set(badges));
}

export default function ChatScreen({ cart, onCartChange }: ChatScreenProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [confirmCard, setConfirmCard] = useState<ConfirmCard | null>(null);
  const [activeOrder, setActiveOrder] = useState<Order | null>(null);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [lastFailedPayload, setLastFailedPayload] = useState<{
    message?: string;
    action?: "message" | "approve" | "reject";
  } | null>(null);
  const [expandedTools, setExpandedTools] = useState<Record<string, boolean>>({});
  const [mobileCartOpen, setMobileCartOpen] = useState(false);
  const [listening, setListening] = useState(false);
  const [speakReplies, setSpeakReplies] = useState(false);

  const inputRef = useRef<HTMLInputElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const speakRepliesRef = useRef(false);
  const speechAvailable = Boolean(getSpeechConstructor());
  const ttsAvailable =
    typeof window !== "undefined" && "speechSynthesis" in window;

  useEffect(() => {
    getChatState("default")
      .then((state) => {
        setMessages(
          state.messages.map((m, idx) => ({
            id: `hist-${idx}`,
            role: m.role,
            text: m.text,
          }))
        );
        setConfirmCard(state.confirm_card);
        onCartChange(state.cart);
        setActiveOrder(state.latest_order);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, confirmCard, streaming]);

  useEffect(() => {
    speakRepliesRef.current = speakReplies;
    if (!speakReplies && ttsAvailable) {
      window.speechSynthesis.cancel();
    }
  }, [speakReplies, ttsAvailable]);

  useEffect(() => {
    return () => {
      if (ttsAvailable) {
        window.speechSynthesis.cancel();
      }
    };
  }, [ttsAvailable]);

  function speakText(text: string) {
    if (!ttsAvailable || !speakRepliesRef.current) return;
    const cleaned = text.replace(/[*_`#]/g, "").trim();
    if (!cleaned) return;
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(cleaned);
    utterance.lang = "en-IN";
    window.speechSynthesis.speak(utterance);
  }

  function toggleSpeak() {
    setSpeakReplies((prev) => !prev);
  }

  // Live order tracking via browser EventSource SSE (/api/orders/{id}/events), updating both panel & chat.
  const lastAnnouncedStatusRef = useRef<string | null>(null);
  useEffect(() => {
    if (!activeOrder || activeOrder.status === "DELIVERED" || activeOrder.status === "CANCELLED") {
      return;
    }
    lastAnnouncedStatusRef.current = activeOrder.status;
    const es = new EventSource(
      `/api/orders/${encodeURIComponent(activeOrder.order_id)}/events`,
      { withCredentials: true }
    );
    const onStatus = (ev: MessageEvent) => {
      try {
        const fresh = JSON.parse(ev.data) as Order;
        setActiveOrder(fresh);
        if (fresh.status && fresh.status !== lastAnnouncedStatusRef.current) {
          lastAnnouncedStatusRef.current = fresh.status;
          const label = fresh.status.replace(/_/g, " ");
          const etaNote =
            fresh.status === "DELIVERED"
              ? "Your order has been delivered!"
              : `Order ${fresh.order_id} update: ${label} (~${fresh.eta_minutes} min left)`;
          setMessages((prev) => [
            ...prev,
            { id: `ord-ev-${Date.now()}`, role: "assistant", text: etaNote },
          ]);
        }
        if (fresh.status === "DELIVERED" || fresh.status === "CANCELLED") {
          es.close();
        }
      } catch {
        // Ignore malformed SSE event frames.
      }
    };
    es.addEventListener("status", onStatus as EventListener);
    es.onerror = () => {
      es.close();
    };
    return () => {
      es.removeEventListener("status", onStatus as EventListener);
      es.close();
    };
  }, [activeOrder?.order_id, activeOrder?.status]);

  async function runTurn(payload: {
    message?: string;
    action?: "message" | "approve" | "reject";
    displayUserText?: string;
  }) {
    if (streaming) return;
    setLastFailedPayload(null);

    const userText = payload.displayUserText ?? payload.message;
    if (userText) {
      setMessages((prev) => [
        ...prev,
        { id: `u-${Date.now()}`, role: "user", text: userText },
      ]);
    }

    const assistantId = `a-${Date.now() + 1}`;
    setMessages((prev) => [
      ...prev,
      { id: assistantId, role: "assistant", text: "", toolCalls: [] },
    ]);
    setStreaming(true);
    let fullReplyText = "";

    try {
      await streamChat(
        { chat_id: "default", message: payload.message, action: payload.action },
        {
          onToken: (chunk) => {
            fullReplyText += chunk;
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, text: m.text + chunk } : m
              )
            );
          },
          onToolStart: (tool) => {
            setMessages((prev) =>
              prev.map((m) => {
                if (m.id !== assistantId) return m;
                const calls = [...(m.toolCalls || [])];
                calls.push({
                  tool_call_id: tool.tool_call_id,
                  name: tool.name,
                  status: "running",
                });
                return { ...m, toolCalls: calls };
              })
            );
          },
          onToolResult: (tool) => {
            setMessages((prev) =>
              prev.map((m) => {
                if (m.id !== assistantId) return m;
                const existing = m.toolCalls || [];
                const idx = existing.findIndex(
                  (t) =>
                    (tool.tool_call_id && t.tool_call_id === tool.tool_call_id) ||
                    (t.name === tool.name && t.status === "running")
                );
                const updated = [...existing];
                if (idx !== -1) {
                  updated[idx] = {
                    ...updated[idx],
                    status: "done",
                    result: tool.result,
                  };
                } else {
                  updated.push({
                    tool_call_id: tool.tool_call_id,
                    name: tool.name,
                    status: "done",
                    result: tool.result,
                  });
                }
                return { ...m, toolCalls: updated };
              })
            );
          },
          onCartUpdate: (freshCart) => {
            onCartChange(freshCart);
          },
          onInterrupt: (card) => {
            setConfirmCard(card);
          },
          onOrderPlaced: (order) => {
            setConfirmCard(null);
            setActiveOrder(order);
          },
          onError: (err) => {
            setLastFailedPayload({
              message: payload.message,
              action: payload.action,
            });
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId
                  ? {
                      ...m,
                      isError: true,
                      text: err.message || "Model error or rate limit reached.",
                    }
                  : m
              )
            );
          },
          onDone: (done) => {
            if (!done.interrupted && done.order_id) {
              setConfirmCard(null);
            }
            if (fullReplyText.trim()) {
              speakText(fullReplyText);
            }
          },
        }
      );
    } catch (err) {
      setLastFailedPayload({
        message: payload.message,
        action: payload.action,
      });
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId
            ? {
                ...m,
                isError: true,
                text:
                  err instanceof Error
                    ? err.message
                    : "Connection error. Your cart is safe.",
              }
            : m
        )
      );
    } finally {
      setStreaming(false);
    }
  }

  function handleSend(e: FormEvent) {
    e.preventDefault();
    const text = input.trim();
    if (!text || streaming) return;
    setInput("");
    runTurn({ message: text, action: "message", displayUserText: text });
  }

  function handleVoice() {
    const SpeechCtor = getSpeechConstructor();
    if (!SpeechCtor || listening) return;
    const rec = new SpeechCtor();
    rec.lang = "en-IN";
    rec.interimResults = false;
    setListening(true);
    rec.onresult = (ev) => {
      const transcript = ev.results[0]?.[0]?.transcript || "";
      if (transcript) {
        setInput(transcript);
      }
    };
    rec.onerror = () => setListening(false);
    rec.onend = () => setListening(false);
    rec.start();
  }

  return (
    <div className="max-w-6xl mx-auto w-full px-4 py-4 flex-1 grid grid-cols-1 lg:grid-cols-[1fr_360px] gap-4">
      {/* Left: Chat + Tool Cards + Confirm Card */}
      <div className="rounded-xl border border-slate-200 bg-white shadow-xs flex flex-col min-h-[72vh] max-h-[82vh]">
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {messages.length === 0 && (
            <div className="rounded-xl bg-slate-50 border border-slate-200 p-5 text-sm text-slate-600">
              <div className="font-semibold text-slate-900 mb-1">
                Ask Genie to order safely
              </div>
              <p className="text-xs leading-relaxed">
                Try: &ldquo;order something spicy under ₹300 that arrives in 30 minutes, no peanuts&rdquo; or &ldquo;a light jain lunch&rdquo;.
              </p>
            </div>
          )}

          {messages.map((m) => {
            const isUser = m.role === "user";
            const badges = summarizeToolBadges(m.toolCalls);
            const hasTools = Boolean(m.toolCalls && m.toolCalls.length > 0);
            const isExpanded = Boolean(expandedTools[m.id]);

            return (
              <div key={m.id} className={`flex flex-col ${isUser ? "items-end" : "items-start"}`}>
                {!isUser && hasTools && (
                  <div className="w-full max-w-xl mb-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs">
                    <button
                      type="button"
                      onClick={() =>
                        setExpandedTools((prev) => ({ ...prev, [m.id]: !prev[m.id] }))
                      }
                      className="w-full flex items-center justify-between font-medium text-slate-700 cursor-pointer"
                    >
                      <span>
                        Tool calls ({m.toolCalls?.length}) —{" "}
                        {m.toolCalls?.some((t) => t.status === "running")
                          ? "running..."
                          : "tap to expand"}
                      </span>
                      <span className="text-slate-400">{isExpanded ? "▲" : "▼"}</span>
                    </button>

                    <div className="mt-1.5 space-y-1 text-[11px] text-slate-600">
                      {m.toolCalls?.map((t, idx) => (
                        <div key={`${t.tool_call_id}-${idx}`}>
                          <div className="flex items-center gap-1.5">
                            <span
                              className={
                                t.status === "running"
                                  ? "text-amber-600"
                                  : t.result?.ok === false
                                    ? "text-rose-600"
                                    : "text-emerald-600"
                              }
                            >
                              {t.status === "running" ? "⏳" : t.result?.ok === false ? "✕" : "✓"}
                            </span>
                            <code className="font-mono text-slate-800">{t.name}</code>
                          </div>
                          {isExpanded && t.result && (
                            <pre className="mt-1 rounded bg-white border border-slate-200 p-2 overflow-x-auto text-[10px] text-slate-700 max-h-40">
                              {JSON.stringify(t.result, null, 2)}
                            </pre>
                          )}
                        </div>
                      ))}
                    </div>

                    {badges.length > 0 && (
                      <div className="mt-2 flex flex-wrap gap-1.5">
                        {badges.map((b) => (
                          <span
                            key={b}
                            className="inline-block rounded-full bg-amber-100 text-amber-800 px-2 py-0.5 text-[10px] font-medium"
                          >
                            {b}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {(m.text || m.isError) && (
                  <div
                    className={`max-w-xl rounded-2xl px-4 py-2.5 text-sm whitespace-pre-wrap leading-relaxed ${
                      isUser
                        ? "bg-indigo-600 text-white"
                        : m.isError
                          ? "bg-rose-50 border border-rose-200 text-rose-800"
                          : "bg-slate-100 text-slate-900"
                    }`}
                  >
                    {m.text}
                  </div>
                )}
              </div>
            );
          })}

          {lastFailedPayload && (
            <div className="flex items-center gap-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
              <span>Model error or rate limit. Your cart is kept intact.</span>
              <button
                type="button"
                onClick={() => runTurn(lastFailedPayload)}
                className="rounded-md bg-rose-600 text-white px-2.5 py-1 font-medium cursor-pointer"
              >
                Retry
              </button>
            </div>
          )}

          {confirmCard && (
            <div className="rounded-xl border-2 border-indigo-500 bg-indigo-50/40 p-4 space-y-3 max-w-xl">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold text-slate-900">
                  {confirmCard.awaiting_second_yes
                    ? "Second confirmation required"
                    : "Confirm your order"}
                </h3>
                <span className="text-[11px] font-mono text-slate-500">
                  {confirmCard.restaurant?.name}
                </span>
              </div>

              <div className="text-xs text-slate-700 space-y-1">
                {confirmCard.items.map((i) => (
                  <div key={i.dish_id} className="flex justify-between">
                    <span>
                      {i.dish_name} × {i.quantity} (Spice {i.spice_level}/5)
                    </span>
                    <span className="font-medium">₹{i.line_total}</span>
                  </div>
                ))}
              </div>

              <div className="text-sm font-semibold text-slate-900 flex justify-between pt-2 border-t border-indigo-100">
                <span>Total ₹{confirmCard.total}</span>
                <span className="text-xs font-normal text-slate-600">
                  Arrives in about {confirmCard.eta_minutes} min
                </span>
              </div>

              {confirmCard.warnings.length > 0 ? (
                <div className="rounded-lg bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-900 space-y-1">
                  {confirmCard.warnings.map((w, idx) => (
                    <div key={idx}>⚠ {w}</div>
                  ))}
                  <div className="font-medium">
                    {confirmCard.awaiting_second_yes
                      ? "Click Confirm again or type 'yes' to place this order."
                      : "A second confirmation is required before placing this order."}
                  </div>
                </div>
              ) : (
                <p className="text-[11px] text-slate-500">
                  A second confirm appears above ₹2,000 or over budget.
                </p>
              )}

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={streaming}
                  onClick={() =>
                    runTurn({
                      action: "approve",
                      displayUserText: confirmCard.awaiting_second_yes
                        ? "Yes, confirm & place order"
                        : "Yes, place order",
                    })
                  }
                  className="rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-xs font-medium px-4 py-2 cursor-pointer"
                >
                  {confirmCard.awaiting_second_yes
                    ? "Yes, confirm & place"
                    : "Yes, place order"}
                </button>
                <button
                  type="button"
                  disabled={streaming}
                  onClick={() => inputRef.current?.focus()}
                  className="rounded-lg border border-slate-300 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium px-4 py-2 cursor-pointer"
                >
                  Change
                </button>
              </div>
            </div>
          )}

          <div ref={bottomRef} />
        </div>

        <div className="border-t border-slate-200 p-3 space-y-2.5 bg-white rounded-b-xl">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap gap-1.5">
              {QUICK_REPLIES.map((qr) => (
                <button
                  key={qr}
                  type="button"
                  disabled={streaming}
                  onClick={() =>
                    runTurn({ message: qr, action: "message", displayUserText: qr })
                  }
                  className="rounded-full border border-slate-300 bg-slate-50 hover:bg-slate-100 px-3 py-1 text-xs text-slate-700 cursor-pointer"
                >
                  {qr}
                </button>
              ))}
            </div>
            <button
              type="button"
              onClick={() => setMobileCartOpen(true)}
              className="lg:hidden rounded-full bg-indigo-50 border border-indigo-200 px-3 py-1 text-xs font-medium text-indigo-700 cursor-pointer"
            >
              Cart ({cart.items.reduce((acc, i) => acc + i.quantity, 0)} · ₹{cart.total})
            </button>
          </div>

          <form onSubmit={handleSend} className="flex items-center gap-2">
            <input
              ref={inputRef}
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={
                confirmCard
                  ? "Type 'yes' to confirm, or ask to change items..."
                  : "Type or speak, English or Hinglish"
              }
              className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
            />
            {speechAvailable && (
              <button
                type="button"
                onClick={handleVoice}
                className={`rounded-lg border px-3 py-2 text-xs font-medium cursor-pointer ${
                  listening
                    ? "border-rose-500 bg-rose-50 text-rose-700"
                    : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                }`}
              >
                {listening ? "Listening..." : "Mic"}
              </button>
            )}
            {ttsAvailable && (
              <button
                type="button"
                onClick={toggleSpeak}
                title="Read Genie replies aloud"
                className={`rounded-lg border px-3 py-2 text-xs font-medium cursor-pointer ${
                  speakReplies
                    ? "border-indigo-500 bg-indigo-50 text-indigo-700"
                    : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                }`}
              >
                {speakReplies ? "Speak On" : "Speak"}
              </button>
            )}
            <button
              type="submit"
              disabled={streaming || !input.trim()}
              className="rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-sm font-medium px-4 py-2 cursor-pointer"
            >
              {streaming ? "..." : "Send"}
            </button>
          </form>
        </div>
      </div>

      {/* Right: Desktop Live Cart + Order Status */}
      <div className="hidden lg:block">
        <CartPanel
          cart={cart}
          activeOrder={activeOrder}
          onCartChange={onCartChange}
          onOrderChange={setActiveOrder}
        />
      </div>

      {/* Mobile Bottom Sheet Cart */}
      {mobileCartOpen && (
        <div className="fixed inset-0 z-50 lg:hidden bg-black/40 flex items-end">
          <div className="w-full max-h-[85vh] overflow-y-auto rounded-t-2xl bg-slate-50 p-4">
            <div className="flex items-center justify-between mb-3">
              <span className="text-sm font-semibold text-slate-900">
                Cart & Order Status
              </span>
              <button
                type="button"
                onClick={() => setMobileCartOpen(false)}
                className="text-xs font-medium text-slate-600 px-2 py-1"
              >
                Close
              </button>
            </div>
            <CartPanel
              cart={cart}
              activeOrder={activeOrder}
              onCartChange={onCartChange}
              onOrderChange={setActiveOrder}
            />
          </div>
        </div>
      )}
    </div>
  );
}
