import { useEffect, useState } from "react";
import { explain } from "./errors.js";
import { useAdmin } from "./context.js";
import text, { fill } from "./text.js";
import { Field, TextArea, primary, secondary, useFocusTargets, useFormHandle, useRowValues } from "./ui.jsx";

// A policy the backend reads a value from carries a number; any other policy is text only. Which
// keys take a value, and their limits, are the backend's (POLICY_RULES): the page only shows them.
const isTyped = (policy) => typeof policy.value === "number";

// What was typed in the value field, sent so the API can judge it: a number when it reads as one,
// null when empty, the text itself otherwise. The API's refusal names the limits.
function typedValue(typed) {
  const value = typed.trim();
  if (value === "") return null;
  return /^-?(\d+|\d*\.\d+)$/.test(value) ? Number(value) : value;
}

function PolicyForm({ policy, title, onSave, onCancel }) {
  const typed = isTyped(policy);
  const [values, setValues] = useRowValues({ title: policy.title, value: typed ? String(policy.value) : "", body: policy.body ?? "" });
  const { pending } = useAdmin();
  const own = useFocusTargets("title");
  const form = useFormHandle();
  const set = (name) => (value) => setValues((v) => ({ ...v, [name]: value }));
  return (
    <form
      ref={form.ref}
      aria-label={title}
      onSubmit={(event) => {
        event.preventDefault();
        onSave(values, form);
      }}
      className="space-y-3 rounded border border-slate-300 bg-white p-3"
    >
      <h3 className="font-semibold">{title}</h3>
      <Field label={text.policies.fieldTitle} value={values.title} onChange={set("title")} inputRef={own.register("title")} />
      {typed && <Field label={text.policies.fieldValue} value={values.value} onChange={set("value")} inputMode="numeric" />}
      <TextArea id={`policy-${policy.key}`} label={typed ? text.policies.fieldBodyOptional : text.policies.fieldBody} value={values.body} onChange={set("body")} />
      <div className="flex gap-2">
        <button type="submit" aria-disabled={pending} className={primary}>
          {text.common.save}
        </button>
        <button type="button" onClick={onCancel} className={secondary}>
          {text.common.cancel}
        </button>
      </div>
    </form>
  );
}

// Only the parts that differ from the policy as the API sent it.
function changesFrom(policy, values) {
  const body = {};
  if (values.title !== policy.title) body.title = values.title;
  if (isTyped(policy)) {
    const value = typedValue(values.value);
    if (value !== policy.value) body.value = value;
  }
  if (values.body !== (policy.body ?? "")) body.body = values.body;
  return body;
}

export default function Policies() {
  const { call, notify, run, headingRef } = useAdmin();
  const [policies, setPolicies] = useState(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [editing, setEditing] = useState(null); // the key of the policy whose form is open
  const focus = useFocusTargets();

  useEffect(() => {
    call("/admin/policies")
      .then((data) => setPolicies(data.policies))
      .catch(() => setLoadFailed(true));
  }, [call]);

  const save = (policy, values, form) =>
    run(async () => {
      const body = changesFrom(policy, values);
      const done = () => focus.closeTo(form, `h:${policy.key}`, () => setEditing(null));
      if (Object.keys(body).length === 0) {
        done();
        return notify("saved", text.common.nothingChanged);
      }
      try {
        const updated = await call(`/admin/policies/${policy.key}`, { method: "PUT", body });
        setPolicies((list) => list.map((p) => (p.key === policy.key ? updated : p)));
        done();
        // The backend keeps each change as a new version; the page says which one this is.
        notify("saved", fill(text.policies.saved, { title: updated.title, version: updated.version }));
      } catch (error) {
        notify("error", explain(error)); // the form stays open with what was typed
      }
    });

  const close = (key) => {
    setEditing(null);
    focus.focusAfterRender(`edit:${key}`);
  };

  return (
    <section className="space-y-4" aria-labelledby="policies-h">
      <h1 id="policies-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.policies.title}
      </h1>
      <p className="text-sm text-slate-700">{text.policies.intro}</p>
      {loadFailed && <p className="text-sm text-red-800">{text.common.loadFailed}</p>}
      {policies === null && !loadFailed && <p className="text-sm">{text.common.loading}</p>}
      {policies?.length === 0 && <p className="text-sm">{text.common.empty}</p>}
      <ul aria-label={text.policies.listLabel} className="space-y-3">
        {(policies ?? []).map((policy) => (
          <li key={policy.key} className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
            <h2 ref={focus.register(`h:${policy.key}`)} tabIndex={-1} className="text-base font-semibold focus:outline-none">
              {policy.title}
            </h2>
            {isTyped(policy) && <p className="font-medium">{fill(text.policies.value, { value: policy.value })}</p>}
            {policy.body && <p className="whitespace-pre-line break-words">{policy.body}</p>}
            <p className="text-slate-700">{fill(text.policies.version, { version: policy.version })}</p>
            {editing === policy.key ? (
              <PolicyForm policy={policy} title={fill(text.policies.editTitle, { name: policy.title })} onSave={(values, form) => save(policy, values, form)} onCancel={() => close(policy.key)} />
            ) : (
              <button ref={focus.register(`edit:${policy.key}`)} onClick={() => setEditing(policy.key)} className={secondary}>
                {fill(text.policies.editButton, { name: policy.title })}
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
