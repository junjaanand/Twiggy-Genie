const CUISINE_BADGE_MAP: Record<string, { bg: string; initials: string }> = {
  "South Indian": { bg: "bg-amber-100 text-amber-800 border-amber-200", initials: "SI" },
  "North Indian": { bg: "bg-orange-100 text-orange-800 border-orange-200", initials: "NI" },
  Chinese: { bg: "bg-rose-100 text-rose-800 border-rose-200", initials: "CH" },
  Biryani: { bg: "bg-yellow-100 text-yellow-800 border-yellow-200", initials: "BY" },
  "Street Food": { bg: "bg-lime-100 text-lime-800 border-lime-200", initials: "SF" },
  Seafood: { bg: "bg-sky-100 text-sky-800 border-sky-200", initials: "SE" },
  Desserts: { bg: "bg-pink-100 text-pink-800 border-pink-200", initials: "DS" },
  Healthy: { bg: "bg-emerald-100 text-emerald-800 border-emerald-200", initials: "HL" },
};

export function cuisineBadge(cuisineOrName: string): { bg: string; initials: string } {
  const hit = CUISINE_BADGE_MAP[cuisineOrName];
  if (hit) return hit;
  const words = cuisineOrName.trim().split(/\s+/);
  const initials =
    words.length >= 2
      ? `${words[0][0] || ""}${words[1][0] || ""}`.toUpperCase()
      : cuisineOrName.slice(0, 2).toUpperCase() || "TG";
  return { bg: "bg-indigo-100 text-indigo-800 border-indigo-200", initials };
}
