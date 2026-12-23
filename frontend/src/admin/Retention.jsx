import { useEffect, useRef, useState } from "react";
import { ApiError } from "../api.js";
import { useAdmin } from "./context.js";
import { explain } from "./errors.js";
import text, { fill } from "./text.js";
import { Confirm, Field, TryAgain, marks, primary, secondary, useFocusTargets } from "./ui.jsx";

const UNTIL_DELETED = "memory_fact"; // kept until the patient deletes it: no period to change
const NEVER_EDITED = ["kept_until_deleted", "retention_not_enforced"]; // refusals no other period can get past
const isKnown = (id) => id !== "other" && Object.hasOwn(text.retention.classes, id);
const wordsOf = (id) => text.retention.classes[isKnown(id) ? id : "other"]; // never the raw name
const period = (days) => {
  if (days === null) return text.retention.noLimit;
  return days === 1 ? text.retention.oneDay : fill(text.retention.days, { count: days });
};
const isShorter = (days, before) => before === null || days < before;

// A new period for one kind of record. `onSubmit` reads the period it has now and answers "ask" when the
// new one is shorter: the question then stands in place of the buttons, so a double click on Save cannot
// answer it, and another number takes it back. `onSave` saves what was confirmed. Both answer
// "refused" when the number has to change and "unsaved" when it can be sent again. Answers can come
// late: focus moves only while it is still in this form, or nowhere, never out of another form.
function PeriodForm({ row, onSubmit, onSave, onCancel }) {
  const [days, setDays] = useState(row.keep_days === null ? "" : String(row.keep_days));
  const [invalid, setInvalid] = useState(null);
  const [asking, setAsking] = useState(false);
  const { notify, pending } = useAdmin();
  const own = useFocusTargets("keep_days");
  const box = useRef(null);
  const form = {
    isOpen: () => box.current !== null,
    hasFocus: () => {
      const at = document.activeElement;
      return at === null || at === document.body || box.current?.contains(at) === true;
    },
  };
  const { name } = wordsOf(row.data_class);
  const title = fill(text.retention.editTitle, { name });
  const change = (value) => {
    if (pending) return;
    setDays(value);
    setAsking(false);
  };
  const refuse = () => {
    setInvalid("keep_days");
    if (form.hasFocus()) own.focusAfterRender("keep_days");
  };
  const submit = async (event) => {
    event.preventDefault();
    if (pending || asking) return;
    setInvalid(null);
    if (!/^\d+$/.test(days.trim()) || Number(days) < 1) {
      refuse();
      return notify("error", text.retention.range);
    }
    const answer = await onSubmit(Number(days), form);
    if (answer === "refused") refuse();
    if (answer !== "ask") return;
    setAsking(true);
    if (form.hasFocus()) own.focusAfterRender("keep"); // never the confirm action
  };
  const keep = () => {
    setAsking(false);
    own.focusAfterRender("save");
  };
  const confirm = async () => {
    const answer = await onSave(Number(days), form);
    if (answer === "refused") refuse();
    if (answer !== "refused" && answer !== "unsaved") return;
    setAsking(false);
    if (form.hasFocus()) own.focusAfterRender("keep_days");
  };
  return (
    <div ref={box} className="space-y-3 rounded border border-slate-300 bg-slate-50 p-3 break-words">
      <form aria-label={title} onSubmit={submit} className="space-y-3">
        <p className="font-semibold">{title}</p>
        <Field label={text.retention.field} value={days} onChange={change} inputRef={own.register("keep_days")} inputMode="numeric" autoComplete="off" aria-disabled={pending} {...marks(invalid, "keep_days")} />
        {!asking && (
          <div className="flex flex-wrap gap-2">
            <button ref={own.register("save")} aria-disabled={pending} className={primary}>
              {text.common.save}
            </button>
            <button type="button" onClick={() => pending || onCancel()} aria-disabled={pending} className={secondary}>
              {text.common.cancel}
            </button>
          </div>
        )}
      </form>
      {asking && (
        <Confirm
          title={fill(text.retention.confirmTitle, { name })}
          body={fill(text.retention.confirmBody, { from: period(row.keep_days), to: period(Number(days)) })}
          keep={text.retention.confirmKeep}
          yes={text.retention.confirmYes}
          onKeep={keep}
          onYes={confirm}
          keepRef={own.register("keep")}
          pending={pending}
        />
      )}
    </div>
  );
}

export default function Retention() {
  const { call, notify, run, pending, headingRef } = useAdmin();
  const [rows, setRows] = useState(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [editing, setEditing] = useState(null); // the class whose form is open
  const [fixed, setFixed] = useState([UNTIL_DELETED]); // with the classes the API said cannot be changed
  const gone = useRef(false);
  const focus = useFocusTargets();

  useEffect(() => {
    gone.current = false;
    let left = false;
    call("/admin/retention")
      .then((answer) => left || setRows(answer.retention))
      .catch(() => {
        if (left) return;
        setLoadFailed(true);
        notify("error", text.retention.failed);
      });
    return () => {
      left = true;
      gone.current = true;
    };
  }, [call, notify]);

  const retry = async () => {
    try {
      const answer = await call("/admin/retention");
      if (gone.current) return false;
      setRows(answer.retention);
      return true;
    } catch {
      if (!gone.current) notify("error", text.retention.failed);
      return false;
    }
  };

  const close = (id) => setEditing((open) => (open === id ? null : open)); // never another class's form
  const closeTo = (id, form, target) => {
    if (form.hasFocus()) focus.focusAfterRender(target);
    close(id);
  };
  const dropRow = (id, form) => {
    if (form.hasFocus()) headingRef.current?.focus();
    close(id);
    setRows((list) => list.filter((r) => r.data_class !== id));
    notify("error", text.retention.gone);
  };

  const put = async (id, days, form) => {
    const { name } = wordsOf(id);
    try {
      const answer = await call(`/admin/retention/${id}`, { method: "PUT", body: { keep_days: days } });
      setRows((list) => list.map((r) => (r.data_class === id ? { ...r, keep_days: answer.keep_days } : r)));
      closeTo(id, form, `edit:${id}`);
      notify("saved", fill(answer.shortened ? text.retention.savedShorter : text.retention.saved, { name, period: period(answer.keep_days) }));
      return "saved";
    } catch (error) {
      if (!(error instanceof ApiError) || error.status >= 500) {
        notify("error", fill(text.retention.unsure, { name })); // it may have been saved
        return "unsaved";
      }
      const code = error.detail?.code;
      if (code === "not_found") {
        dropRow(id, form);
        return "closed";
      }
      if (NEVER_EDITED.includes(code)) {
        closeTo(id, form, `h:${id}`);
        setFixed((list) => [...list, id]);
        notify("error", explain(error));
        return "closed";
      }
      const handoff = id === "handoff_text" ? text.retention.textTooLong : text.retention.recordTooShort;
      notify("error", error.status === 422 ? text.retention.range : explain(error, { handoff_text_outlives_metadata: handoff }));
      return "refused";
    }
  };
  const save = (id, days, form) => run(() => put(id, days, form));

  // Reads the periods again first, so the question is about the period the class has now, also when
  // another admin changed it meanwhile. A form closed during the read asks and saves nothing.
  const submit = (id, days, form) =>
    run(async () => {
      let list;
      try {
        list = (await call("/admin/retention")).retention;
      } catch (error) {
        notify("error", explain(error));
        return "unsaved";
      }
      if (gone.current) return "closed";
      setRows(list);
      if (!form.isOpen()) return "closed";
      const now = list.find((r) => r.data_class === id);
      if (!now) {
        dropRow(id, form);
        return "closed";
      }
      if (now.keep_days === days) {
        closeTo(id, form, `edit:${id}`);
        notify("saved", fill(text.retention.alreadyKept, { name: wordsOf(id).name, period: period(days) }));
        return "closed";
      }
      return isShorter(days, now.keep_days) ? "ask" : put(id, days, form);
    });

  return (
    <section className="space-y-4" aria-labelledby="retention-h">
      <h1 id="retention-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.retention.title}
      </h1>
      <p className="text-sm text-slate-700">{text.retention.intro}</p>
      {rows === null && loadFailed && <TryAgain load={retry} />}
      {rows === null && (!loadFailed || pending) && <p className="text-sm">{text.common.loading}</p>}
      {rows?.length === 0 && <p className="text-sm">{text.common.empty}</p>}
      {rows?.length > 0 && (
        <ul aria-label={text.retention.listLabel} className="space-y-3">
          {rows.map((row) => {
            const id = row.data_class;
            const { name, about } = wordsOf(id);
            const untilDeleted = id === UNTIL_DELETED && row.keep_days === null;
            const canEdit = isKnown(id) && !fixed.includes(id);
            return (
              <li key={id} className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
                <h2 ref={focus.register(`h:${id}`)} tabIndex={-1} className="text-base font-semibold focus:outline-none">
                  {name}
                </h2>
                <p>{about}</p>
                <p className="font-medium">{untilDeleted ? text.retention.untilDeleted : fill(text.retention.keptFor, { period: period(row.keep_days) })}</p>
                {!canEdit && !untilDeleted && <p>{text.retention.fixed}</p>}
                {canEdit && editing !== id && (
                  <button ref={focus.register(`edit:${id}`)} onClick={() => setEditing(id)} className={secondary}>
                    {fill(text.retention.editButton, { name })}
                  </button>
                )}
                {canEdit && editing === id && (
                  <PeriodForm
                    row={row}
                    onSubmit={(days, form) => submit(id, days, form)}
                    onSave={(days, form) => save(id, days, form)}
                    onCancel={() => {
                      close(id);
                      focus.focusAfterRender(`edit:${id}`);
                    }}
                  />
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
