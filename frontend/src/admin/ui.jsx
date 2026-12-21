import { useEffect, useRef } from "react";

export function Field({ label, value, onChange, inputRef, ...rest }) {
  return (
    <label className="block text-sm">
      {label}
      <input ref={inputRef} className="mt-1 block min-h-11 w-full rounded border border-slate-400 px-2 py-1" value={value} onChange={(e) => onChange(e.target.value)} {...rest} />
    </label>
  );
}

export const primary = "min-h-11 rounded bg-slate-800 px-4 text-white focus:outline-2 focus:outline-offset-2 focus:outline-teal-700 aria-disabled:opacity-60";
export const secondary = "min-h-11 rounded border border-slate-500 bg-white px-4 text-slate-900 focus:outline-2 focus:outline-offset-2 focus:outline-teal-700 aria-disabled:opacity-60";
export const danger = "min-h-11 rounded border border-red-700 bg-white px-4 text-red-800 focus:outline-2 focus:outline-offset-2 focus:outline-teal-700 aria-disabled:opacity-60";

// Registers the controls a page may need to focus, and moves focus to one after the render that
// follows an action. A control that an action removes or replaces hands focus to a named neighbour
// instead of dropping it on the page body.
export function useFocusTargets(initial = null) {
  const elements = useRef(new Map());
  const wanted = useRef(initial); // a form passes its first field, so focus lands there on mount
  useEffect(() => {
    if (wanted.current == null) return;
    const el = elements.current.get(wanted.current);
    if (el) {
      wanted.current = null;
      el.focus();
    }
  });
  return {
    register: (key) => (el) => {
      if (el) elements.current.set(key, el);
      else elements.current.delete(key);
    },
    focusAfterRender: (key) => {
      wanted.current = key;
    },
  };
}
