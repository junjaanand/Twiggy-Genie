import { useEffect, useState } from "react";
import { addToCartApi, cancelOrder, getOrders } from "../api";
import type { Cart, Order } from "../types";
import { cuisineBadge } from "../utils/cuisine";

interface OrdersScreenProps {
  onReordered: (cart: Cart) => void;
}

export default function OrdersScreen({ onReordered }: OrdersScreenProps) {
  const [orders, setOrders] = useState<Order[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  async function refresh() {
    try {
      const res = await getOrders();
      setOrders(res.orders);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load orders");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 8000);
    return () => clearInterval(timer);
  }, []);

  async function handleCancel(orderId: string) {
    setBusyId(orderId);
    try {
      const updated = await cancelOrder(orderId);
      setOrders((prev) =>
        prev.map((o) => (o.order_id === orderId ? updated : o))
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not cancel order");
    } finally {
      setBusyId(null);
    }
  }

  async function handleReorder(order: Order) {
    setBusyId(order.order_id);
    setError(null);
    try {
      let latestCart: Cart | null = null;
      for (const item of order.items) {
        latestCart = await addToCartApi(item.dish_id, item.quantity);
      }
      if (latestCart) {
        onReordered(latestCart);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reorder failed");
    } finally {
      setBusyId(null);
    }
  }

  if (loading) {
    return (
      <div className="max-w-3xl mx-auto px-4 py-10 text-sm text-slate-500">
        Loading your orders...
      </div>
    );
  }

  return (
    <div className="max-w-3xl mx-auto px-4 py-6 space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-slate-900">Your Orders</h2>
        <button
          type="button"
          onClick={refresh}
          className="text-xs font-medium text-indigo-600 hover:underline cursor-pointer"
        >
          Refresh
        </button>
      </div>

      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-3 py-2 text-xs text-rose-700">
          {error}
        </div>
      )}

      {orders.length === 0 ? (
        <div className="rounded-xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500">
          No orders yet. Start chatting with Genie to place your first order!
        </div>
      ) : (
        orders.map((o) => {
          const badge = cuisineBadge(o.restaurant_name);
          const canCancel = o.status === "PLACED" || o.status === "ACCEPTED";
          return (
            <div
              key={o.order_id}
              className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs space-y-3"
            >
              <div className="flex items-center justify-between gap-3">
                <div className="flex items-center gap-3 min-w-0">
                  <span
                    className={`h-9 w-9 shrink-0 rounded-lg border flex items-center justify-center text-xs font-bold ${badge.bg}`}
                  >
                    {badge.initials}
                  </span>
                  <div className="min-w-0">
                    <div className="font-semibold text-slate-900 truncate">
                      {o.restaurant_name}
                    </div>
                    <div className="text-xs text-slate-500 font-mono">
                      {o.order_id} · {new Date(o.placed_at).toLocaleString()}
                    </div>
                  </div>
                </div>
                <div className="text-right shrink-0">
                  <span
                    className={`inline-block rounded-full px-2.5 py-0.5 text-xs font-medium ${
                      o.status === "DELIVERED"
                        ? "bg-emerald-50 text-emerald-700"
                        : o.status === "CANCELLED"
                          ? "bg-rose-50 text-rose-700"
                          : "bg-indigo-50 text-indigo-700"
                    }`}
                  >
                    {o.status}
                  </span>
                  {o.status !== "DELIVERED" && o.status !== "CANCELLED" && (
                    <div className="text-[11px] text-slate-500 mt-0.5">
                      ~{o.eta_minutes} min left
                    </div>
                  )}
                </div>
              </div>

              <div className="border-t border-slate-100 pt-2.5 space-y-1">
                {o.items.map((item) => (
                  <div
                    key={`${o.order_id}-${item.dish_id}-${item.added_by}`}
                    className="flex justify-between text-xs text-slate-700"
                  >
                    <span>
                      {item.dish_name} × {item.quantity}
                    </span>
                    <span>₹{item.line_total}</span>
                  </div>
                ))}
              </div>

              <div className="border-t border-slate-100 pt-2.5 flex items-center justify-between">
                <span className="text-sm font-semibold text-slate-900">
                  Total ₹{o.total}
                </span>
                <div className="flex items-center gap-2">
                  {canCancel && (
                    <button
                      type="button"
                      disabled={busyId === o.order_id}
                      onClick={() => handleCancel(o.order_id)}
                      className="rounded-lg border border-rose-200 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-50 cursor-pointer"
                    >
                      Cancel
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={busyId === o.order_id}
                    onClick={() => handleReorder(o)}
                    className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 cursor-pointer"
                  >
                    Reorder
                  </button>
                </div>
              </div>
            </div>
          );
        })
      )}
    </div>
  );
}
