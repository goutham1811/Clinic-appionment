import { useEffect, useRef } from "react";
import { useAdmin } from "./context.js";
import text from "./text.js";

export function Field({ label, value, onChange, inputRef, ...rest }) {
  return (
    <label className="block text-sm">
      {label}
      <input ref={inputRef} className="mt-1 block min-h-11 w-full rounded border border-slate-400 px-2 py-1" value={value} onChange={(e) => onChange(e.target.value)} {...rest} />
    </label>
  );
}

// A multi-line field. The label is tied by id, not wrapped, so its name is the label alone.
export function TextArea({ id, label, value, onChange, inputRef, ...rest }) {
  return (
    <div className="text-sm">
      <label htmlFor={id} className="block">
        {label}
      </label>
      <textarea id={id} ref={inputRef} rows={3} className="mt-1 block w-full rounded border border-slate-400 px-2 py-1" value={value} onChange={(e) => onChange(e.target.value)} {...rest} />
    </div>
  );
}

// A choice from a list the API gave: each option shows a name, its value is the id. The first option
// is the empty choice, with its own words.
export function Select({ id, label, empty, options, value, onChange, inputRef, ...rest }) {
  return (
    <div className="text-sm">
      <label htmlFor={id} className="block">
        {label}
      </label>
      <select id={id} ref={inputRef} value={value} onChange={(e) => onChange(e.target.value)} className="mt-1 block min-h-11 w-full rounded border border-slate-400 bg-white px-2" {...rest}>
        <option value="">{empty}</option>
        {options.map((option) => (
          <option key={option.id} value={option.id}>
            {option.label}
          </option>
        ))}
      </select>
    </div>
  );
}

// The props that mark a form control: `data-field` names the API field it sends, `aria-invalid` is
// set while the last refusal was about it.
export const marks = (invalid, field) => ({ "data-field": field, "aria-invalid": invalid === field ? true : undefined });

export const primary = "min-h-11 rounded bg-slate-800 px-4 text-white focus:outline-2 focus:outline-offset-2 focus:outline-teal-700 aria-disabled:opacity-60";
export const secondary = "min-h-11 rounded border border-slate-500 bg-white px-4 text-slate-900 focus:outline-2 focus:outline-offset-2 focus:outline-teal-700 aria-disabled:opacity-60";
export const danger = "min-h-11 rounded border border-red-700 bg-white px-4 text-red-800 focus:outline-2 focus:outline-offset-2 focus:outline-teal-700 aria-disabled:opacity-60";

// Registers the controls a page may need to focus, and moves focus to one after the render that
// follows an action. A control that an action removes or replaces hands focus to a named neighbour
// instead of dropping it on the page body. A target whose control is not there by the render after
// next is dropped (its part of the page was closed meanwhile), so it can never pull focus later.
export function useFocusTargets(initial = null) {
  const elements = useRef(new Map());
  const wanted = useRef(initial); // a form passes its first field, so focus lands there on mount
  const waited = useRef(0); // renders the wanted target has not been found in
  useEffect(() => {
    if (wanted.current == null) return;
    const el = elements.current.get(wanted.current);
    if (el) {
      wanted.current = null;
      el.focus();
    } else if ((waited.current += 1) > 1) wanted.current = null;
  });
  return {
    register: (key) => (el) => {
      if (el) elements.current.set(key, el);
      else elements.current.delete(key);
    },
    focusAfterRender: (key) => {
      wanted.current = key;
      waited.current = 0;
    },
  };
}

// The confirm step a destructive action opens. The safe choice comes first and is the one a page
// focuses; Escape is the same as choosing it. Neither does anything while the action runs.
export function Confirm({ title, body, keep, yes, onKeep, onYes, keepRef, pending }) {
  const stay = () => pending || onKeep();
  return (
    <div role="group" aria-label={title} onKeyDown={(e) => e.key === "Escape" && stay()} className="space-y-2 rounded border border-red-300 bg-red-50 p-3 text-sm">
      <p className="font-semibold">{title}</p>
      <p>{body}</p>
      <div className="flex flex-wrap gap-2">
        <button ref={keepRef} onClick={stay} aria-disabled={pending} className={secondary}>
          {keep}
        </button>
        <button onClick={onYes} aria-disabled={pending} className={danger}>
          {yes}
        </button>
      </div>
    </div>
  );
}

// For a page whose first load failed. `load` answers true once the page is shown; this button then
// goes away, so focus moves to the page's heading, unless the reader has moved on meanwhile.
export function TryAgain({ load }) {
  const { run, pending, headingRef } = useAdmin();
  const button = useRef(null);
  const again = () =>
    run(async () => {
      if (!(await load())) return;
      const at = document.activeElement;
      if (at === null || at === document.body || at === button.current) headingRef.current?.focus();
    });
  return (
    <button ref={button} onClick={again} aria-disabled={pending} className={primary}>
      {text.common.tryAgain}
    </button>
  );
}
