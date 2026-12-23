import type { Cart, ConfirmCard, GroupGuest, GroupState, Order, Profile } from "./types";

async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    ...init,
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const detail =
      typeof data?.detail === "string"
        ? data.detail
        : data?.detail?.reason || data?.message || `HTTP ${resp.status}`;
    throw new Error(detail);
  }
  return data as T;
}

export const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"] as const;
export const ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"] as const;
export const DIETS = [
  { id: "veg", label: "Vegetarian" },
  { id: "jain", label: "Jain" },
  { id: "eggetarian", label: "Eggetarian" },
  { id: "nonveg", label: "Non-Veg" },
] as const;

export async function healthCheck(): Promise<boolean> {
  try {
    const resp = await fetch("/health", { credentials: "include" });
    return resp.ok;
  } catch {
    return false;
  }
}

export function signup(payload: {
  email: string;
  password: string;
  city: string;
  address: string;
  diet: string;
  allergens: string[];
  budget: number;
}): Promise<Profile> {
  return jsonFetch<Profile>("/api/auth/signup", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function login(payload: { email: string; password: string }): Promise<Profile> {
  return jsonFetch<Profile>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function logout(): Promise<{ status: string }> {
  return jsonFetch<{ status: string }>("/api/auth/logout", { method: "POST" });
}

export function getProfile(): Promise<Profile> {
  return jsonFetch<Profile>("/api/profile");
}

export function updateProfile(payload: {
  address?: string;
  city?: string;
  diet?: string;
  allergens?: string[];
  budget?: number;
}): Promise<Profile> {
  return jsonFetch<Profile>("/api/profile", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function createMcpToken(): Promise<{ token: string }> {
  return jsonFetch<{ token: string }>("/api/auth/mcp-token", { method: "POST" });
}

export function getCart(): Promise<Cart> {
  return jsonFetch<Cart>("/api/cart");
}

export function addToCartApi(dish_id: string, quantity = 1): Promise<Cart> {
  return jsonFetch<Cart>("/api/cart", {
    method: "POST",
    body: JSON.stringify({ dish_id, quantity }),
  });
}

export function patchCartItem(dish_id: string, quantity: number): Promise<Cart> {
  return jsonFetch<Cart>("/api/cart", {
    method: "PATCH",
    body: JSON.stringify({ dish_id, quantity }),
  });
}

export function getOrders(): Promise<{ orders: Order[] }> {
  return jsonFetch<{ orders: Order[] }>("/api/orders");
}

export function getOrder(orderId: string): Promise<Order> {
  return jsonFetch<Order>(`/api/orders/${encodeURIComponent(orderId)}`);
}

export function cancelOrder(orderId: string): Promise<Order> {
  return jsonFetch<Order>(`/api/orders/${encodeURIComponent(orderId)}/cancel`, {
    method: "POST",
  });
}

export function getChatState(chatId = "default"): Promise<{
  thread_id: string;
  messages: { role: "user" | "assistant"; text: string }[];
  confirm_card: ConfirmCard | null;
  cart: Cart;
  latest_order: Order | null;
}> {
  return jsonFetch(`/api/chat/state?chat_id=${encodeURIComponent(chatId)}`);
}

export interface StreamCallbacks {
  onToken: (text: string) => void;
  onToolStart: (tool: { tool_call_id: string; name: string }) => void;
  onToolResult: (tool: { tool_call_id: string; name: string; result?: Record<string, unknown> }) => void;
  onCartUpdate: (cart: Cart) => void;
  onInterrupt: (card: ConfirmCard) => void;
  onOrderPlaced: (order: Order) => void;
  onError: (err: { code?: string; message: string }) => void;
  onDone: (done: { interrupted: boolean; text?: string; order_id?: string | null }) => void;
}

export async function streamChat(
  payload: { chat_id?: string; message?: string; action?: "message" | "approve" | "reject" },
  cb: StreamCallbacks
): Promise<void> {
  const resp = await fetch("/api/chat", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: "default", ...payload }),
  });
  if (!resp.ok || !resp.body) {
    throw new Error(`Chat request failed (HTTP ${resp.status})`);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let currentEvent = "message";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let nlIdx: number;
    while ((nlIdx = buffer.indexOf("\n")) !== -1) {
      const line = buffer.slice(0, nlIdx).replace(/\r$/, "");
      buffer = buffer.slice(nlIdx + 1);

      if (line.startsWith("event: ")) {
        currentEvent = line.slice(7).trim();
      } else if (line.startsWith("data: ")) {
        const raw = line.slice(6).trim();
        if (!raw) continue;
        const parsed = JSON.parse(raw);
        if (currentEvent === "token") cb.onToken(parsed.text || "");
        else if (currentEvent === "tool_start") cb.onToolStart(parsed);
        else if (currentEvent === "tool_result") cb.onToolResult(parsed);
        else if (currentEvent === "cart_update" && parsed.cart) cb.onCartUpdate(parsed.cart);
        else if (currentEvent === "interrupt" && parsed.confirm_card) cb.onInterrupt(parsed.confirm_card);
        else if (currentEvent === "order_placed" && parsed.order) cb.onOrderPlaced(parsed.order);
        else if (currentEvent === "error") cb.onError(parsed);
        else if (currentEvent === "done") cb.onDone(parsed);
      } else if (line === "") {
        currentEvent = "message";
      }
    }
  }
}

export function createGroupLink(): Promise<{
  ok: boolean;
  code: string;
  share_path: string;
  expires_at: string;
}> {
  return jsonFetch("/api/group", { method: "POST" });
}

export function getGroupState(
  code: string,
  guestId?: string,
  restaurantId?: string
): Promise<GroupState> {
  const qs = new URLSearchParams();
  if (guestId) qs.set("guest_id", guestId);
  if (restaurantId) qs.set("restaurant_id", restaurantId);
  const query = qs.toString() ? `?${qs.toString()}` : "";
  return jsonFetch<GroupState>(`/api/group/${encodeURIComponent(code)}${query}`);
}

export function joinGroup(
  code: string,
  payload: { name: string; diet: string; allergens: string[] }
): Promise<{ ok: boolean; guest: GroupGuest }> {
  return jsonFetch(`/api/group/${encodeURIComponent(code)}/join`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function addGroupItem(
  code: string,
  payload: { guest_id: string; dish_id: string; quantity?: number }
): Promise<GroupState> {
  return jsonFetch<GroupState>(`/api/group/${encodeURIComponent(code)}/items`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateGroupItem(
  code: string,
  payload: { guest_id: string; dish_id: string; quantity: number }
): Promise<GroupState> {
  return jsonFetch<GroupState>(`/api/group/${encodeURIComponent(code)}/items`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}
