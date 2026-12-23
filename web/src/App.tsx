import { useEffect, useState } from "react";
import { getCart, getProfile, healthCheck, logout } from "./api";
import AuthScreen from "./components/AuthScreen";
import ChatScreen from "./components/ChatScreen";
import GroupJoinScreen from "./components/GroupJoinScreen";
import OrdersScreen from "./components/OrdersScreen";
import ProfileScreen from "./components/ProfileScreen";
import type { Cart, Profile } from "./types";

const EMPTY_CART: Cart = {
  restaurant: null,
  items: [],
  total: 0,
  eta_minutes: 0,
  warnings: [],
  cart_hash: "",
  checked_constraints: { diet: "veg", allergens: [], budget: 500 },
};

export default function App() {
  const groupMatch =
    typeof window !== "undefined"
      ? window.location.pathname.match(/^\/group\/([^/]+)\/?$/)
      : null;

  const [booting, setBooting] = useState(!groupMatch);
  const [serverWaking, setServerWaking] = useState(false);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [cart, setCart] = useState<Cart>(EMPTY_CART);
  const [tab, setTab] = useState<"chat" | "orders" | "profile">("chat");

  useEffect(() => {
    if (groupMatch) return;
    let active = true;
    const wakeTimer = setTimeout(() => {
      if (active) setServerWaking(true);
    }, 900);

    (async () => {
      await healthCheck();
      try {
        const prof = await getProfile();
        if (!active) return;
        setProfile(prof);
        const c = await getCart();
        if (active) setCart(c);
      } catch {
        if (active) setProfile(null);
      } finally {
        clearTimeout(wakeTimer);
        if (active) {
          setServerWaking(false);
          setBooting(false);
        }
      }
    })();

    return () => {
      active = false;
      clearTimeout(wakeTimer);
    };
  }, []);

  async function handleSignedIn(prof: Profile) {
    setProfile(prof);
    setTab("chat");
    try {
      setCart(await getCart());
    } catch {
      setCart(EMPTY_CART);
    }
  }

  async function handleLogout() {
    await logout().catch(() => {});
    setProfile(null);
    setCart(EMPTY_CART);
  }

  if (groupMatch) {
    return <GroupJoinScreen code={decodeURIComponent(groupMatch[1])} />;
  }

  if (booting) {
    return (
      <div className="min-h-screen bg-slate-50 flex items-center justify-center px-4">
        <div className="rounded-xl border border-slate-200 bg-white px-6 py-5 shadow-xs text-center max-w-sm">
          <div className="text-base font-semibold text-slate-900">Twiggy Genie</div>
          <p className="text-xs text-slate-500 mt-1.5">
            {serverWaking
              ? "Server is waking up — connecting to Neon Postgres..."
              : "Loading your profile and safety rules..."}
          </p>
        </div>
      </div>
    );
  }

  if (!profile) {
    return <AuthScreen onSuccess={handleSignedIn} />;
  }

  const allergenSummary =
    profile.allergens.length > 0
      ? `No ${profile.allergens.join(", ")}`
      : "No allergens";

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      <header className="border-b border-slate-200 bg-white px-4 py-3">
        <div className="max-w-6xl mx-auto flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <span className="font-bold text-base tracking-tight text-slate-900">
              Twiggy Genie
            </span>
            <span className="text-xs text-slate-500">
              {profile.city} · {profile.diet} · {allergenSummary} · Budget ₹{profile.budget}
            </span>
          </div>

          <nav className="flex items-center gap-1.5 text-xs font-medium">
            {(["chat", "orders", "profile"] as const).map((t) => (
              <button
                key={t}
                type="button"
                onClick={() => setTab(t)}
                className={`px-3 py-1.5 rounded-lg capitalize cursor-pointer ${
                  tab === t
                    ? "bg-indigo-50 text-indigo-700"
                    : "text-slate-600 hover:bg-slate-100"
                }`}
              >
                {t}
              </button>
            ))}
            <button
              type="button"
              onClick={handleLogout}
              className="px-3 py-1.5 rounded-lg text-slate-500 hover:bg-slate-100 cursor-pointer"
            >
              Sign out
            </button>
          </nav>
        </div>
      </header>

      {tab === "chat" && (
        <ChatScreen
          cart={cart}
          onCartChange={setCart}
        />
      )}
      {tab === "orders" && (
        <OrdersScreen
          onReordered={(newCart) => {
            setCart(newCart);
            setTab("chat");
          }}
        />
      )}
      {tab === "profile" && (
        <ProfileScreen
          profile={profile}
          onUpdate={async (updated) => {
            setProfile(updated);
            try {
              setCart(await getCart());
            } catch {
              // ignore
            }
          }}
        />
      )}
    </div>
  );
}
