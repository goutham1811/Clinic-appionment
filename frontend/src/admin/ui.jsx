import { useEffect, useRef, useState } from "react";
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

// True while focus is still inside `el`, or nowhere. An answer that comes late moves focus only then,
// never out of another form the admin has opened, or a link they have gone on to, meanwhile. Asked
// after the answer and before the page changes, while `el` is still on it.
export const holdsFocus = (el) => {
  const at = document.activeElement;
  return at === null || at === document.body || el?.contains(at) === true;
};

// What an inline form hands its page with a save, for an answer that comes late: whether this very form
// is still open (not the same one opened again), and whether focus is still in it, or nowhere.
export function useFormHandle() {
  const ref = useRef(null);
  return { ref, isOpen: () => ref.current !== null, hasFocus: () => holdsFocus(ref.current) };
}

// What the fields of an edit form hold; `row` is what the row holds now, by field. A field left as it
// was follows the row when a late save changes it, so a form opened again never sends old values back.
export function useRowValues(row) {
  const [values, setValues] = useState(row);
  const [was, setWas] = useState(row); // the row the fields were last in step with
  const same = (a, b) => String(a) === String(b); // a list by its items
  const moved = Object.keys(row).filter((name) => !same(row[name], was[name]));
  if (moved.length > 0) {
    setWas(row);
    setValues((v) => ({ ...v, ...Object.fromEntries(moved.filter((name) => same(v[name], was[name])).map((name) => [name, row[name]])) }));
  }
  return [values, setValues];
}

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
  const focusAfterRender = (key) => {
    wanted.current = key;
    waited.current = 0;
  };
  return {
    register: (key) => (el) => {
      if (el) elements.current.set(key, el);
      else elements.current.delete(key);
    },
    focusAfterRender,
    holds: (key) => holdsFocus(elements.current.get(key)),
    // Ends a save: closes `form` (see useFormHandle) only if it is still open, and moves focus only from it.
    closeTo: (form, key, close) => {
      if (form.hasFocus()) focusAfterRender(key);
      if (form.isOpen()) close();
    },
  };
}

// For `onClickCapture`: the second press of a mouse double click does nothing, so it never answers
// what the first one brought. A key press has detail 0.
export const ignoreSecondPress = (event) => {
  if (event.detail <= 1) return;
  event.preventDefault();
  event.stopPropagation();
};

// The confirm step a destructive action opens. The safe choice comes first and is the one a page
// focuses; Escape is the same as choosing it. Neither does anything while the action runs. Opening it
// clears the last notice, so an old error never stands beside a new question. `onYes` gets the check
// for whether focus is still in the question.
export function Confirm({ title, body, keep, yes, onKeep, onYes, keepRef, pending }) {
  const { notify } = useAdmin();
  const box = useRef(null);
  useEffect(() => {
    notify("saved", "");
    // The second press of the double click that opened this lands beside the safe choice, and would
    // drop focus on the page body. The first single press ends the watch.
    const press = (event) => {
      if (event.detail > 1) event.preventDefault();
      else document.removeEventListener("mousedown", press);
    };
    document.addEventListener("mousedown", press);
    return () => document.removeEventListener("mousedown", press);
  }, []);
  const stay = () => pending || onKeep();
  // The page moves when the question opens, so that second press can also land on an answer. It was
  // aimed at the button that asked, so it answers nothing.
  return (
    <div ref={box} role="group" aria-label={title} onClickCapture={ignoreSecondPress} onKeyDown={(e) => e.key === "Escape" && stay()} className="space-y-2 rounded border border-red-300 bg-red-50 p-3 text-sm">
      <p className="font-semibold">{title}</p>
      <p>{body}</p>
      <div className="flex flex-wrap gap-2">
        <button ref={keepRef} onClick={stay} aria-disabled={pending} className={secondary}>
          {keep}
        </button>
        <button onClick={() => onYes(() => holdsFocus(box.current))} aria-disabled={pending} className={danger}>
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
      if ((await load()) && holdsFocus(button.current)) headingRef.current?.focus();
    });
  return (
    <button ref={button} onClick={again} aria-disabled={pending} className={primary}>
      {text.common.tryAgain}
    </button>
  );
}
