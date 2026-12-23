export interface Profile {
  user_id: string;
  email: string;
  address: string;
  lat: number;
  lng: number;
  city: string;
  diet: "veg" | "jain" | "eggetarian" | "nonveg" | string;
  allergens: string[];
  budget: number;
}

export interface CartItem {
  dish_id: string;
  dish_name: string;
  category: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  unit_price: number;
  quantity: number;
  line_total: number;
  prep_minutes: number;
  added_by: string;
}

export interface CartRestaurant {
  id: string;
  name: string;
  cuisine: string;
  is_open: boolean;
  travel_minutes: number;
}

export interface Cart {
  restaurant: CartRestaurant | null;
  items: CartItem[];
  total: number;
  eta_minutes: number;
  warnings: string[];
  cart_hash: string;
  checked_constraints: {
    diet: string;
    allergens: string[];
    budget: number;
  };
}

export interface ConfirmCard {
  confirmation_id: string;
  restaurant: CartRestaurant | null;
  items: CartItem[];
  total: number;
  eta_minutes: number;
  warnings: string[];
  requires_second_confirmation: boolean;
  awaiting_second_yes: boolean;
  expires_at: string;
}

export interface OrderItem {
  dish_id: string;
  dish_name: string;
  unit_price: number;
  quantity: number;
  line_total: number;
  added_by: string;
}

export interface Order {
  order_id: string;
  restaurant_id: string;
  restaurant_name: string;
  status: "PLACED" | "ACCEPTED" | "PREPARING" | "OUT_FOR_DELIVERY" | "DELIVERED" | "CANCELLED" | string;
  eta_minutes: number;
  total: number;
  placed_at: string;
  cancelled_at: string | null;
  items: OrderItem[];
}

export interface ToolCallTrace {
  tool_call_id: string;
  name: string;
  status: "running" | "done";
  result?: Record<string, unknown>;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  toolCalls?: ToolCallTrace[];
  isError?: boolean;
}
