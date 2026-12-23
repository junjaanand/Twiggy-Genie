"""Category mapping for the 46 base dish names in twiggy_genie_v1."""

import re

BASE_DISH_CATEGORIES: dict[str, str] = {
    "Aloo Paratha": "bread",
    "Bhel Puri": "chaat",
    "Butter Chicken": "curry",
    "Chettinad Chicken": "curry",
    "Chicken Kathi Roll": "roll",
    "Chilli Paneer": "starter",
    "Chocolate Brownie": "dessert",
    "Chole Bhature": "main",
    "Crab Masala": "curry",
    "Dabeli": "snack",
    "Dal Makhani": "curry",
    "Egg Biryani": "biryani",
    "Egg Fried Rice": "rice",
    "Fish Fry": "starter",
    "Fruit Custard": "dessert",
    "Grilled Chicken Bowl": "bowl",
    "Gulab Jamun": "dessert",
    "Hyderabadi Chicken Biryani": "biryani",
    "Idli Sambar": "tiffin",
    "Jeera Rice": "rice",
    "Kadai Paneer": "curry",
    "Kung Pao Chicken": "starter",
    "Lemon Rice": "rice",
    "Masala Dosa": "tiffin",
    "Medu Vada": "tiffin",
    "Millet Khichdi": "bowl",
    "Mutton Biryani": "biryani",
    "Mysore Masala Dosa": "tiffin",
    "Paneer Biryani": "biryani",
    "Paneer Butter Masala": "curry",
    "Paneer Tikka Salad": "salad",
    "Pani Puri": "chaat",
    "Pav Bhaji": "snack",
    "Peanut Chikki": "dessert",
    "Prawn Curry": "curry",
    "Quinoa Salad": "salad",
    "Rasmalai": "dessert",
    "Rava Upma": "tiffin",
    "Rogan Josh": "curry",
    "Schezwan Fried Rice": "rice",
    "Sprouts Chaat": "salad",
    "Vada Pav": "snack",
    "Veg Dum Biryani": "biryani",
    "Veg Hakka Noodles": "noodles",
    "Veg Manchurian": "starter",
    "Veg Thali (Coastal)": "thali",
}

_VARIANT_SUFFIX_RE = re.compile(r" \((Combo|Large|Regular|Special)\)$")


def base_dish_name(dish_name: str) -> str:
    """Strip size/combo variant suffix to recover the canonical base dish name."""
    return _VARIANT_SUFFIX_RE.sub("", dish_name.strip())


def dish_category(dish_name: str) -> str:
    """Map any dish name in the dataset to its normalized category."""
    return BASE_DISH_CATEGORIES.get(base_dish_name(dish_name), "other")
