"""Typed Pydantic schemas for all 11 Twiggy Genie MCP tools."""

from pydantic import BaseModel, Field


class DishOut(BaseModel):
    id: str
    restaurant_id: str
    name: str
    category: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str] = Field(default_factory=list)
    price: int
    prep_minutes: int
    eta_minutes: int
    rating: float


class SearchRestaurantItem(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    travel_minutes: int
    eta_minutes: int
    matching_dishes: list[DishOut] = Field(default_factory=list)


class ClosedMatchItem(BaseModel):
    id: str
    name: str
    cuisine: str
    rating: float
    is_open: bool
    closed_reason: str


class SimilarRestaurantOut(BaseModel):
    id: str
    name: str
    cuisine: str
    rating: float
    is_open: bool


class NearestSafeDishOut(DishOut):
    restaurant_name: str
    cuisine: str


class CloseMatchesOut(BaseModel):
    similar_restaurants: list[SimilarRestaurantOut] = Field(default_factory=list)
    nearest_safe_dishes: list[NearestSafeDishOut] = Field(default_factory=list)


class SearchRestaurantsOut(BaseModel):
    city: str
    diet: str
    allergens: list[str] = Field(default_factory=list)
    restaurants: list[SearchRestaurantItem] = Field(default_factory=list)
    total_matching_restaurants: int
    hidden_count: int
    hidden_reasons: dict[str, int] = Field(default_factory=dict)
    closed_matches: list[ClosedMatchItem] = Field(default_factory=list)
    close_matches: CloseMatchesOut | None = None


class MenuRestaurantInfo(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    closed_reason: str | None = None
    travel_minutes: int


class NotFoundRestaurantStub(BaseModel):
    id: str
    name: str
    cuisine: str


class MenuOut(BaseModel):
    found: bool
    error_code: str | None = None
    reason: str | None = None
    restaurant: MenuRestaurantInfo | None = None
    safe_dishes: list[DishOut] = Field(default_factory=list)
    hidden_count: int = 0
    hidden_reasons: dict[str, int] = Field(default_factory=dict)
    close_matches: list[NotFoundRestaurantStub] = Field(default_factory=list)


class CartRestaurantOut(BaseModel):
    id: str
    name: str
    cuisine: str
    is_open: bool
    travel_minutes: int


class CartItemOut(BaseModel):
    dish_id: str
    dish_name: str
    category: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str] = Field(default_factory=list)
    unit_price: int
    quantity: int
    line_total: int
    prep_minutes: int
    added_by: str


class CheckedConstraintsOut(BaseModel):
    diet: str
    allergens: list[str] = Field(default_factory=list)
    budget: int


class CartOut(BaseModel):
    restaurant: CartRestaurantOut | None = None
    items: list[CartItemOut] = Field(default_factory=list)
    total: int
    eta_minutes: int
    warnings: list[str] = Field(default_factory=list)
    cart_hash: str
    checked_constraints: CheckedConstraintsOut


class CartMutationOut(BaseModel):
    ok: bool
    error_code: str | None = None
    reason: str | None = None
    cart: CartOut | None = None


class PreviewRestaurantOut(BaseModel):
    id: str
    name: str


class PreviewItemOut(BaseModel):
    dish_id: str
    dish_name: str
    unit_price: int
    quantity: int
    line_total: int
    spice_level: int


class PreviewOrderOut(BaseModel):
    ok: bool
    error_code: str | None = None
    reason: str | None = None
    confirmation_id: str | None = None
    expires_at: str | None = None
    restaurant: PreviewRestaurantOut | None = None
    items: list[PreviewItemOut] = Field(default_factory=list)
    total: int | None = None
    eta_minutes: int | None = None
    warnings: list[str] = Field(default_factory=list)
    requires_second_confirmation: bool = False


class PlaceOrderOut(BaseModel):
    ok: bool
    error_code: str | None = None
    reason: str | None = None
    order_id: str | None = None
    status: str | None = None
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    total: int | None = None
    eta_minutes: int | None = None


class OrderItemOut(BaseModel):
    dish_id: str
    dish_name: str
    unit_price: int
    quantity: int
    line_total: int
    added_by: str


class OrderStatusOut(BaseModel):
    ok: bool = True
    error_code: str | None = None
    reason: str | None = None
    order_id: str | None = None
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    status: str | None = None
    eta_minutes: int | None = None
    total: int | None = None
    placed_at: str | None = None
    cancelled_at: str | None = None
    items: list[OrderItemOut] = Field(default_factory=list)


class UsualOrderItemOut(BaseModel):
    dish_id: str
    dish_name: str
    quantity: int
    unit_price: int


class UsualOrderOut(BaseModel):
    restaurant_id: str
    restaurant_name: str
    order_count: int
    items: list[UsualOrderItemOut] = Field(default_factory=list)
    total: int


class PastOrdersOut(BaseModel):
    orders: list[OrderStatusOut] = Field(default_factory=list)
    usual_orders: list[UsualOrderOut] = Field(default_factory=list)


class AddRestrictionOut(BaseModel):
    ok: bool
    error_code: str | None = None
    reason: str | None = None
    diet: str | None = None
    allergens: list[str] = Field(default_factory=list)
