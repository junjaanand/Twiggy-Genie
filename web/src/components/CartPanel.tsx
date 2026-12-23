import { useEffect, useState } from "react";
import { cancelOrder, createGroupLink, getCart, patchCartItem } from "../api";
import type { Cart, Order } from "../types";
import { cuisineBadge } from "../utils/cuisine";

interface CartPanelProps {
  cart: Cart;
  activeOrder: Order | null;
  onCartChange: (cart: Cart) => void;
  onOrderChange: (order: Order) => void;
}

const STAGES = [
  { key: "PLACED", label: "Placed" },
  { key: "ACCEPTED", label: "Accepted" },
  { key: "PREPARING", label: "Preparing" },
  { key: "OUT_FOR_DELIVERY", label: "Out for delivery" },
  { key: "DELIVERED", label: "Delivered" },
] as const;

export default function CartPanel({
  cart,
  activeOrder,
  onCartChange,
  onOrderChange,
}: CartPanelProps) {
  const [busyDishId, setBusyDishId] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [shareUrl, setShareUrl] = useState<string | null>(null);
  const [shareLoading, setShareLoading] = useState(false);
  const [shareCopied, setShareCopied] = useState(false);
  const [shareErr, setShareErr] = useState<string | null>(null);

  useEffect(() => {
    if (!shareUrl) return;
    const timer = setInterval(() => {
      getCart()
        .then(onCartChange)
        .catch(() => {});
    }, 4000);
    return () => clearInterval(timer);
  }, [shareUrl, onCartChange]);

  async function handleShareCart() {
    setShareLoading(true);
    setShareErr(null);
    setShareCopied(false);
    try {
      const res = await createGroupLink();
      const url = `${window.location.origin}${res.share_path}`;
      setShareUrl(url);
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(url).catch(() => {});
        setShareCopied(true);
      }
    } catch (err) {
      setShareErr(err instanceof Error ? err.message : "Could not create group link");
    } finally {
      setShareLoading(false);
    }
  }

  async function changeQty(dishId: string, newQty: number) {
    setBusyDishId(dishId);
    try {
      const updated = await patchCartItem(dishId, Math.max(0, newQty));
      onCartChange(updated);
    } finally {
      setBusyDishId(null);
    }
  }

  async function handleCancelActive() {
    if (!activeOrder) return;
    setCancelling(true);
    try {
      const updated = await cancelOrder(activeOrder.order_id);
      onOrderChange(updated);
    } finally {
      setCancelling(false);
    }
  }

  const badge = cart.restaurant ? cuisineBadge(cart.restaurant.cuisine) : null;
  const activeStageIdx = activeOrder
    ? STAGES.findIndex((s) => s.key === activeOrder.status)
    : -1;

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-sm font-semibold text-slate-900">Your cart</h2>
          {cart.restaurant && !cart.restaurant.is_open && (
            <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-200 text-slate-600">
              Closed
            </span>
          )}
        </div>

        {!cart.restaurant || cart.items.length === 0 ? (
          <div className="py-6 text-center text-xs text-slate-500">
            Cart is empty. Ask Genie for spicy food, biryani, desserts, or anything safe for your diet.
          </div>
        ) : (
          <div className={cart.restaurant.is_open ? "" : "opacity-60"}>
            <div className="flex items-center gap-2.5 pb-3 mb-3 border-b border-slate-100">
              {badge && (
                <span
                  className={`inline-flex h-8 w-8 items-center justify-center rounded-lg border text-xs font-bold ${badge.bg}`}
                >
                  {badge.initials}
                </span>
              )}
              <div className="min-w-0">
                <div className="text-sm font-medium text-slate-900 truncate">
                  {cart.restaurant.name}
                </div>
                <div className="text-xs text-slate-500">{cart.restaurant.cuisine}</div>
              </div>
            </div>

            <div className="space-y-2.5">
              {cart.items.map((item) => (
                <div
                  key={`${item.dish_id}-${item.added_by}`}
                  className="flex items-start justify-between gap-2 text-sm"
                >
                  <div className="min-w-0">
                    <div className="font-medium text-slate-800 truncate">
                      {item.dish_name}
                    </div>
                    <div className="text-[11px] text-slate-500">
                      ₹{item.unit_price} · Spice {item.spice_level}/5
                      {item.added_by !== "user" ? ` · Added by ${item.added_by}` : ""}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    {item.added_by === "user" ? (
                      <div className="inline-flex items-center rounded-md border border-slate-200 bg-slate-50 text-xs">
                        <button
                          type="button"
                          disabled={busyDishId === item.dish_id}
                          onClick={() => changeQty(item.dish_id, item.quantity - 1)}
                          className="px-2 py-0.5 hover:bg-slate-200 cursor-pointer"
                        >
                          −
                        </button>
                        <span className="px-2 font-medium">{item.quantity}</span>
                        <button
                          type="button"
                          disabled={busyDishId === item.dish_id}
                          onClick={() => changeQty(item.dish_id, item.quantity + 1)}
                          className="px-2 py-0.5 hover:bg-slate-200 cursor-pointer"
                        >
                          +
                        </button>
                      </div>
                    ) : (
                      <span className="text-xs font-medium text-slate-600 px-1.5 py-0.5 rounded bg-slate-100">
                        {item.quantity}×
                      </span>
                    )}
                    <span className="text-sm font-medium text-slate-900 w-14 text-right">
                      ₹{item.line_total}
                    </span>
                  </div>
                </div>
              ))}
            </div>

            <div className="mt-4 pt-3 border-t border-slate-100 space-y-1.5">
              <div className="flex items-center justify-between text-sm font-semibold text-slate-900">
                <span>Total</span>
                <span>₹{cart.total}</span>
              </div>
              <div className="text-xs text-slate-600">
                Arrives in about {cart.eta_minutes} min
              </div>
              <div className="text-xs text-emerald-700 font-medium">
                Checked: {cart.checked_constraints.diet}
                {cart.checked_constraints.allergens.length > 0
                  ? `, no ${cart.checked_constraints.allergens.join(", ")}`
                  : ", no allergen conflicts"}
              </div>
            </div>

            {cart.warnings.length > 0 && (
              <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-xs text-amber-800 space-y-1">
                {cart.warnings.map((w, idx) => (
                  <div key={idx}>⚠ {w}</div>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="mt-3 pt-3 border-t border-slate-100">
          <button
            type="button"
            disabled={shareLoading}
            onClick={handleShareCart}
            className="w-full rounded-lg border border-slate-300 bg-white hover:bg-slate-50 disabled:opacity-50 text-slate-700 text-xs font-medium py-2 cursor-pointer"
          >
            {shareLoading ? "Creating link..." : "Share cart with friends"}
          </button>
          {shareErr && (
            <p className="mt-1.5 text-[11px] text-rose-700 text-center">{shareErr}</p>
          )}
          {shareUrl && (
            <div className="mt-2 rounded-lg border border-indigo-200 bg-indigo-50/60 p-2.5 text-[11px] space-y-1.5">
              <div className="flex items-center justify-between text-indigo-900 font-medium">
                <span>Group cart link live (6h)</span>
                {shareCopied && <span className="text-emerald-700">Copied!</span>}
              </div>
              <div className="flex items-center gap-1.5">
                <input
                  type="text"
                  readOnly
                  value={shareUrl}
                  onFocus={(e) => e.target.select()}
                  className="flex-1 rounded border border-indigo-200 bg-white px-2 py-1 font-mono text-[11px] text-slate-700"
                />
                <button
                  type="button"
                  onClick={() => {
                    navigator.clipboard?.writeText(shareUrl).catch(() => {});
                    setShareCopied(true);
                  }}
                  className="rounded bg-indigo-600 text-white px-2 py-1 font-medium cursor-pointer"
                >
                  Copy
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-semibold text-slate-900">Order status</h3>
          {activeOrder && (
            <span className="text-[11px] font-mono text-slate-500">
              {activeOrder.order_id}
            </span>
          )}
        </div>

        {!activeOrder ? (
          <div className="space-y-2 text-xs text-slate-400">
            {STAGES.map((st) => (
              <div key={st.key} className="flex items-center gap-2.5">
                <span className="h-2.5 w-2.5 rounded-full bg-slate-200" />
                <span>{st.label}</span>
              </div>
            ))}
            <p className="pt-1 text-[11px] text-slate-500">
              Updates live after you confirm an order
            </p>
          </div>
        ) : activeOrder.status === "CANCELLED" ? (
          <div className="rounded-lg bg-rose-50 border border-rose-200 px-3 py-2 text-xs text-rose-700">
            Order {activeOrder.order_id} was cancelled.
          </div>
        ) : (
          <div className="space-y-2.5">
            {STAGES.map((st, idx) => {
              const reached = idx <= activeStageIdx;
              const current = idx === activeStageIdx;
              return (
                <div key={st.key} className="flex items-center gap-2.5 text-xs">
                  <span
                    className={`h-2.5 w-2.5 rounded-full ${
                      current
                        ? "bg-indigo-600 ring-4 ring-indigo-100"
                        : reached
                          ? "bg-emerald-500"
                          : "bg-slate-200"
                    }`}
                  />
                  <span
                    className={
                      current
                        ? "font-semibold text-indigo-700"
                        : reached
                          ? "text-slate-800"
                          : "text-slate-400"
                    }
                  >
                    {st.label}
                  </span>
                </div>
              );
            })}
            <div className="pt-2 flex items-center justify-between text-xs text-slate-600 border-t border-slate-100">
              <span>
                {activeOrder.status === "DELIVERED"
                  ? "Delivered!"
                  : `ETA ~${activeOrder.eta_minutes} min`}
              </span>
              {(activeOrder.status === "PLACED" || activeOrder.status === "ACCEPTED") && (
                <button
                  type="button"
                  disabled={cancelling}
                  onClick={handleCancelActive}
                  className="text-rose-600 hover:underline font-medium cursor-pointer"
                >
                  {cancelling ? "Cancelling..." : "Cancel order"}
                </button>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
