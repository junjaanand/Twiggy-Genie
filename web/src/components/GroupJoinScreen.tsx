import { useEffect, useState, type FormEvent } from "react";
import {
  addGroupItem,
  getGroupState,
  joinGroup,
  updateGroupItem,
} from "../api";
import type { GroupState } from "../types";

interface GroupJoinScreenProps {
  code: string;
}

const ALLERGEN_OPTIONS = [
  "peanut",
  "dairy",
  "gluten",
  "egg",
  "shellfish",
  "soy",
  "tree_nut",
  "sesame",
] as const;

export default function GroupJoinScreen({ code }: GroupJoinScreenProps) {
  const storageKey = `twiggy_group_guest_${code}`;
  const [guestId, setGuestId] = useState<string | null>(() =>
    sessionStorage.getItem(storageKey)
  );
  const [state, setState] = useState<GroupState | null>(null);
  const [selectedRestId, setSelectedRestId] = useState<string | undefined>(
    undefined
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyDish, setBusyDish] = useState<string | null>(null);

  // Join form
  const [name, setName] = useState("");
  const [diet, setDiet] = useState("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [joining, setJoining] = useState(false);

  async function refresh(gid = guestId, restId = selectedRestId) {
    try {
      const next = await getGroupState(code, gid ?? undefined, restId);
      setState(next);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load group cart");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
    const timer = setInterval(() => {
      refresh();
    }, 3500);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [code, guestId, selectedRestId]);

  function toggleAllergen(item: string) {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item]
    );
  }

  async function handleJoin(e: FormEvent) {
    e.preventDefault();
    if (!name.trim() || joining) return;
    setJoining(true);
    setError(null);
    try {
      const res = await joinGroup(code, {
        name: name.trim(),
        diet,
        allergens,
      });
      sessionStorage.setItem(storageKey, res.guest.guest_id);
      setGuestId(res.guest.guest_id);
      await refresh(res.guest.guest_id, selectedRestId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to join group");
    } finally {
      setJoining(false);
    }
  }

  async function handleAdd(dishId: string) {
    if (!guestId || busyDish) return;
    setBusyDish(dishId);
    setError(null);
    try {
      const next = await addGroupItem(code, {
        guest_id: guestId,
        dish_id: dishId,
        quantity: 1,
      });
      setState(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add dish");
    } finally {
      setBusyDish(null);
    }
  }

  async function handleUpdateQty(dishId: string, quantity: number) {
    if (!guestId || busyDish) return;
    setBusyDish(dishId);
    setError(null);
    try {
      const next = await updateGroupItem(code, {
        guest_id: guestId,
        dish_id: dishId,
        quantity: Math.max(0, quantity),
      });
      setState(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update item");
    } finally {
      setBusyDish(null);
    }
  }

  if (loading) {
    return (
      <div className="min-h-screen bg-slate-50 flex items-center justify-center text-sm text-slate-600">
        Loading shared group cart...
      </div>
    );
  }

  if (!state) {
    return (
      <div className="min-h-screen bg-slate-50 flex items-center justify-center px-4">
        <div className="max-w-md w-full rounded-xl border border-slate-200 bg-white p-6 text-center space-y-3">
          <div className="text-base font-semibold text-slate-900">
            Group order link unavailable
          </div>
          <p className="text-xs text-rose-700">{error || "Link expired or invalid."}</p>
          <a
            href="/"
            className="inline-block rounded-lg bg-indigo-600 text-white text-xs font-medium px-4 py-2"
          >
            Go to Twiggy Genie
          </a>
        </div>
      </div>
    );
  }

  const activeGuest = state.active_guest;
  const lockedRest = state.cart.restaurant;

  return (
    <div className="min-h-screen bg-slate-50">
      <header className="border-b border-slate-200 bg-white px-4 py-3">
        <div className="max-w-5xl mx-auto flex flex-wrap items-center justify-between gap-2">
          <div>
            <span className="font-bold text-base text-slate-900">Twiggy Group Cart</span>
            <span className="ml-2 text-xs text-slate-500">
              {state.city} · Host ({state.host_diet}) · Code {state.code}
            </span>
          </div>
          <a
            href="/"
            className="text-xs font-medium text-indigo-700 hover:underline"
          >
            Open Genie App
          </a>
        </div>
      </header>

      <main className="max-w-5xl mx-auto px-4 py-5 grid grid-cols-1 lg:grid-cols-[1fr_340px] gap-4">
        <div className="space-y-4">
          {error && (
            <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
              {error}
            </div>
          )}

          {!activeGuest ? (
            <form
              onSubmit={handleJoin}
              className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs space-y-4"
            >
              <div>
                <h1 className="text-sm font-semibold text-slate-900">
                  Join this shared cart
                </h1>
                <p className="text-xs text-slate-500 mt-0.5">
                  Your diet and allergies are enforced in code on every dish you add.
                </p>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    Your name
                  </label>
                  <input
                    type="text"
                    required
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="e.g. Aman"
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    Diet
                  </label>
                  <select
                    value={diet}
                    onChange={(e) => setDiet(e.target.value)}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white"
                  >
                    <option value="veg">Veg</option>
                    <option value="jain">Jain</option>
                    <option value="eggetarian">Eggetarian</option>
                    <option value="nonveg">Non-veg</option>
                  </select>
                </div>
              </div>

              <div>
                <div className="text-xs font-medium text-slate-700 mb-1.5">
                  Allergens to block
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {ALLERGEN_OPTIONS.map((a) => {
                    const checked = allergens.includes(a);
                    return (
                      <button
                        key={a}
                        type="button"
                        onClick={() => toggleAllergen(a)}
                        className={`rounded-full border px-2.5 py-1 text-xs cursor-pointer ${
                          checked
                            ? "border-rose-500 bg-rose-50 text-rose-700 font-medium"
                            : "border-slate-300 bg-white text-slate-600"
                        }`}
                      >
                        {a}
                      </button>
                    );
                  })}
                </div>
              </div>

              <button
                type="submit"
                disabled={joining || !name.trim()}
                className="rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-xs font-medium px-4 py-2 cursor-pointer"
              >
                {joining ? "Joining..." : "Join & Pick Dishes"}
              </button>
            </form>
          ) : (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-3 text-xs text-emerald-900 flex flex-wrap items-center justify-between gap-2">
              <div>
                Joined as <strong>{activeGuest.name}</strong> · Diet:{" "}
                <strong>{activeGuest.diet}</strong>
                {activeGuest.allergens.length > 0 && (
                  <> · Blocking: {activeGuest.allergens.join(", ")}</>
                )}
              </div>
              <button
                type="button"
                onClick={() => {
                  sessionStorage.removeItem(storageKey);
                  setGuestId(null);
                }}
                className="text-emerald-800 underline cursor-pointer"
              >
                Switch person
              </button>
            </div>
          )}

          {!lockedRest && state.open_restaurants.length > 0 && (
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <label className="block text-xs font-medium text-slate-700 mb-1.5">
                Pick an open restaurant in {state.city}
              </label>
              <select
                value={state.menu?.restaurant.id || ""}
                onChange={(e) => setSelectedRestId(e.target.value)}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white"
              >
                {state.open_restaurants.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name} ({r.cuisine} · {r.rating}★ · ~{r.travel_minutes} min)
                  </option>
                ))}
              </select>
            </div>
          )}

          {state.menu && (
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs space-y-3">
              <div className="flex items-center justify-between border-b border-slate-100 pb-2">
                <div>
                  <h2 className="text-sm font-semibold text-slate-900">
                    {state.menu.restaurant.name}
                  </h2>
                  <p className="text-xs text-slate-500">
                    {state.menu.restaurant.cuisine} · {state.menu.restaurant.city}
                    {lockedRest ? " · Locked to active cart" : ""}
                  </p>
                </div>
              </div>

              <div className="divide-y divide-slate-100">
                {state.menu.dishes.map((dish) => (
                  <div
                    key={dish.id}
                    className={`py-2.5 flex items-center justify-between gap-3 ${
                      dish.is_safe ? "" : "opacity-55"
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="text-sm font-medium text-slate-900 flex flex-wrap items-center gap-1.5">
                        <span>{dish.name}</span>
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 text-slate-600">
                          {dish.veg_type}
                          {dish.jain_friendly ? " · Jain" : ""}
                        </span>
                      </div>
                      <div className="text-xs text-slate-500">
                        ₹{dish.price} · Spice {dish.spice_level}/5
                        {dish.allergens.length > 0
                          ? ` · Allergens: ${dish.allergens.join(", ")}`
                          : ""}
                      </div>
                      {dish.blocked_reason && (
                        <div className="text-[11px] text-rose-700 mt-0.5">
                          Blocked: {dish.blocked_reason}
                        </div>
                      )}
                    </div>

                    <button
                      type="button"
                      disabled={!activeGuest || !dish.is_safe || busyDish === dish.id}
                      onClick={() => handleAdd(dish.id)}
                      className="shrink-0 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:bg-slate-200 disabled:text-slate-500 text-white text-xs font-medium px-3 py-1.5 cursor-pointer"
                    >
                      {busyDish === dish.id ? "..." : "Add"}
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* Shared Cart Sidebar */}
        <aside className="space-y-4">
          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
            <h2 className="text-sm font-semibold text-slate-900 mb-3">
              Shared Cart ({state.cart.items.reduce((a, i) => a + i.quantity, 0)})
            </h2>
            {state.cart.items.length === 0 ? (
              <p className="text-xs text-slate-500">No items added yet.</p>
            ) : (
              <div className="space-y-2.5">
                {state.cart.items.map((item) => {
                  const mine =
                    Boolean(activeGuest) && item.added_by === activeGuest?.name;
                  return (
                    <div
                      key={`${item.dish_id}-${item.added_by}`}
                      className="flex items-start justify-between gap-2 text-xs"
                    >
                      <div className="min-w-0">
                        <div className="font-medium text-slate-800 truncate">
                          {item.dish_name}
                        </div>
                        <div className="text-slate-500">
                          {item.added_by === "user"
                            ? "Added by host"
                            : `Added by ${item.added_by}`}
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        {mine ? (
                          <div className="inline-flex items-center rounded border border-slate-200 bg-slate-50">
                            <button
                              type="button"
                              onClick={() =>
                                handleUpdateQty(item.dish_id, item.quantity - 1)
                              }
                              className="px-1.5 py-0.5 cursor-pointer"
                            >
                              −
                            </button>
                            <span className="px-1.5 font-medium">{item.quantity}</span>
                            <button
                              type="button"
                              onClick={() =>
                                handleUpdateQty(item.dish_id, item.quantity + 1)
                              }
                              className="px-1.5 py-0.5 cursor-pointer"
                            >
                              +
                            </button>
                          </div>
                        ) : (
                          <span className="text-slate-600">{item.quantity}×</span>
                        )}
                        <span className="font-medium text-slate-900 w-12 text-right">
                          ₹{item.line_total}
                        </span>
                      </div>
                    </div>
                  );
                })}
                <div className="pt-2 border-t border-slate-100 flex justify-between text-sm font-semibold text-slate-900">
                  <span>Total</span>
                  <span>₹{state.cart.total}</span>
                </div>
                <p className="text-[11px] text-slate-500">
                  Only the host can preview and place the final order.
                </p>
              </div>
            )}
          </div>

          {state.guests.length > 0 && (
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <h3 className="text-xs font-semibold text-slate-700 mb-2">
                Joined Friends ({state.guests.length})
              </h3>
              <ul className="space-y-1 text-xs text-slate-600">
                {state.guests.map((g) => (
                  <li key={g.guest_id}>
                    <strong>{g.name}</strong> · {g.diet}
                    {g.allergens.length > 0 ? ` (no ${g.allergens.join(", ")})` : ""}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </aside>
      </main>
    </div>
  );
}
