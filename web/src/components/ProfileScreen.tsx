import { useState, type FormEvent } from "react";
import { ALLERGENS, CITIES, DIETS, createMcpToken, updateProfile } from "../api";
import type { Profile } from "../types";

interface ProfileScreenProps {
  profile: Profile;
  onUpdate: (profile: Profile) => void;
}

export default function ProfileScreen({ profile, onUpdate }: ProfileScreenProps) {
  const [city, setCity] = useState(profile.city);
  const [address, setAddress] = useState(profile.address);
  const [diet, setDiet] = useState(profile.diet);
  const [allergens, setAllergens] = useState<string[]>(profile.allergens);
  const [budget, setBudget] = useState(profile.budget);
  const [saving, setSaving] = useState(false);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [mcpToken, setMcpToken] = useState<string | null>(null);
  const [minting, setMinting] = useState(false);
  const [copied, setCopied] = useState(false);

  function toggleAllergen(item: string) {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((x) => x !== item) : [...prev, item]
    );
  }

  async function handleSave(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setSavedMsg(null);
    try {
      const updated = await updateProfile({
        city,
        address,
        diet,
        allergens,
        budget,
      });
      onUpdate(updated);
      setSavedMsg("Profile saved. Rules updated for your next search and order.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save profile");
    } finally {
      setSaving(false);
    }
  }

  async function handleMintToken() {
    setMinting(true);
    setCopied(false);
    try {
      const res = await createMcpToken();
      setMcpToken(res.token);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create MCP token");
    } finally {
      setMinting(false);
    }
  }

  async function handleCopy() {
    if (!mcpToken) return;
    await navigator.clipboard.writeText(mcpToken);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  return (
    <div className="max-w-3xl mx-auto px-4 py-6 space-y-6">
      <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
        <h2 className="text-lg font-semibold text-slate-900">Your Profile & Safety Rules</h2>
        <p className="text-xs text-slate-500 mt-1">
          Allergens and diet are enforced strictly in backend code. Profile is the only place you can loosen restrictions.
        </p>

        <form onSubmit={handleSave} className="mt-5 space-y-4">
          <div className="grid sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">City</label>
              <select
                value={city}
                onChange={(e) => setCity(e.target.value)}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white"
              >
                {CITIES.map((c) => (
                  <option key={c} value={c}>{c}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Default Budget (₹)
              </label>
              <input
                type="number"
                min={50}
                step={50}
                value={budget}
                onChange={(e) => setBudget(Number(e.target.value) || 500)}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">
              Delivery Address
            </label>
            <input
              type="text"
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1.5">Diet</label>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
              {DIETS.map((d) => (
                <button
                  type="button"
                  key={d.id}
                  onClick={() => setDiet(d.id)}
                  className={`px-3 py-2 rounded-lg border text-xs font-medium cursor-pointer ${
                    diet === d.id
                      ? "border-indigo-600 bg-indigo-50 text-indigo-800"
                      : "border-slate-200 text-slate-700 hover:bg-slate-50"
                  }`}
                >
                  {d.label}
                </button>
              ))}
            </div>
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1.5">
              Blocked Allergens
            </label>
            <div className="flex flex-wrap gap-2">
              {ALLERGENS.map((a) => {
                const active = allergens.includes(a);
                return (
                  <button
                    type="button"
                    key={a}
                    onClick={() => toggleAllergen(a)}
                    className={`px-3 py-1.5 rounded-full border text-xs cursor-pointer ${
                      active
                        ? "border-rose-500 bg-rose-50 text-rose-700 font-medium"
                        : "border-slate-200 text-slate-600 hover:bg-slate-50"
                    }`}
                  >
                    {a.replace("_", " ")}
                  </button>
                );
              })}
            </div>
          </div>

          {error && (
            <div className="rounded-lg bg-rose-50 border border-rose-200 px-3 py-2 text-xs text-rose-700">
              {error}
            </div>
          )}
          {savedMsg && (
            <div className="rounded-lg bg-emerald-50 border border-emerald-200 px-3 py-2 text-xs text-emerald-700">
              {savedMsg}
            </div>
          )}

          <button
            type="submit"
            disabled={saving}
            className="rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-sm font-medium px-5 py-2 cursor-pointer"
          >
            {saving ? "Saving..." : "Save changes"}
          </button>
        </form>
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
        <div className="flex items-start justify-between gap-4">
          <div>
            <h3 className="text-base font-semibold text-slate-900">Connect an External AI Assistant</h3>
            <p className="text-xs text-slate-500 mt-1">
              Generate a personal Bearer token for Claude Desktop, Cursor, or MCP Inspector pointing at{" "}
              <code className="bg-slate-100 px-1.5 py-0.5 rounded">
                {window.location.origin}/mcp
              </code>
            </p>
          </div>
          <button
            type="button"
            onClick={handleMintToken}
            disabled={minting}
            className="shrink-0 rounded-lg border border-slate-300 bg-white hover:bg-slate-50 text-slate-800 text-xs font-medium px-3.5 py-2 cursor-pointer"
          >
            {minting ? "Generating..." : mcpToken ? "Regenerate MCP token" : "Copy / Generate MCP token"}
          </button>
        </div>

        {mcpToken && (
          <div className="mt-4 flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3">
            <code className="flex-1 text-xs text-slate-800 break-all">{mcpToken}</code>
            <button
              type="button"
              onClick={handleCopy}
              className="rounded-md bg-slate-900 text-white text-xs px-3 py-1.5 cursor-pointer shrink-0"
            >
              {copied ? "Copied!" : "Copy"}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
