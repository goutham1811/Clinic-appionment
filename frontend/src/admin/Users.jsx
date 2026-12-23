import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api.js";
import { explain, explainCreate } from "./errors.js";
import { useAdmin } from "./context.js";
import text, { fill } from "./text.js";
import { Confirm, Field, Select, danger, holdsFocus, marks, primary, secondary, useFocusTargets } from "./ui.jsx";
import { fullWhen } from "./when.js";

const CREATE_ROLES = ["staff", "admin"]; // the roles POST /admin/users takes, and PATCH changes
const ADD_FIELDS = ["name", "email", "password", "role", "branch_id", "save"];

// A new account (POST /admin/users). A staff account belongs to one branch; an admin to none.
// `onSave` answers the field a refusal is about ("save" when it names none), so focus goes there.
function AddUserForm({ branches, onSave, onCancel }) {
  const [values, setValues] = useState({ name: "", email: "", password: "", role: "", branch_id: "" });
  const [invalid, setInvalid] = useState(null); // { field } of the last refusal; a new object each time, so focus moves again
  const { pending } = useAdmin();
  const own = useFocusTargets("name");
  const set = (name) => (value) => setValues((v) => ({ ...v, [name]: value }));
  const mark = (field) => ({ ...marks(invalid?.field, field), inputRef: own.register(field) });
  const submit = async (event) => {
    event.preventDefault();
    const bad = await onSave(values);
    if (typeof bad !== "string") return; // added (the form is gone), or another action was running
    const field = ADD_FIELDS.includes(bad) ? bad : "save";
    setInvalid({ field });
    own.focusAfterRender(field);
  };
  return (
    <form aria-label={text.users.addTitle} onSubmit={submit} className="space-y-3 rounded border border-slate-300 bg-white p-3 text-sm">
      <h2 className="font-semibold">{text.users.addTitle}</h2>
      <Field label={text.users.fieldName} value={values.name} onChange={set("name")} autoComplete="off" {...mark("name")} />
      <Field label={text.users.fieldEmail} value={values.email} onChange={set("email")} inputMode="email" autoComplete="off" {...mark("email")} />
      <div className="space-y-1">
        <Field label={text.users.fieldPassword} type="password" value={values.password} onChange={set("password")} autoComplete="new-password" aria-describedby="add-user-password-help" {...mark("password")} />
        <p id="add-user-password-help" className="text-slate-700">
          {text.users.passwordHelp}
        </p>
      </div>
      <Select id="add-user-role" label={text.users.fieldRole} empty={text.users.chooseRole} options={CREATE_ROLES.map((r) => ({ id: r, label: text.users.roles[r] }))} value={values.role} onChange={set("role")} {...mark("role")} />
      {values.role === "staff" && (
        <Select id="add-user-branch" label={text.users.fieldBranch} empty={text.users.chooseBranch} options={branches.map((b) => ({ id: b.id, label: b.name }))} value={values.branch_id} onChange={set("branch_id")} {...mark("branch_id")} />
      )}
      <div className="flex gap-2">
        <button ref={own.register("save")} type="submit" aria-disabled={pending} className={primary}>
          {text.common.save}
        </button>
        <button type="button" onClick={() => pending || onCancel()} aria-disabled={pending} className={secondary}>
          {text.common.cancel}
        </button>
      </div>
    </form>
  );
}

// The authenticator secret and setup link of a new account. The API gives them once, in the answer
// to the create; they live in the shell's memory only, are put on screen only when asked for, and are
// dropped when this is closed or the session ends.
function Enrolment({ enrolment, onClose, headingRef }) {
  const [shown, setShown] = useState(false);
  const [closing, setClosing] = useState(false);
  const focus = useFocusTargets();
  const title = fill(text.users.enrolTitle, { email: enrolment.email });
  return (
    <section aria-label={title} className="space-y-3 rounded border border-teal-700 bg-white p-3 text-sm">
      <h2 ref={headingRef} tabIndex={-1} className="break-words text-base font-semibold focus:outline-none">
        {title}
      </h2>
      <p>{text.users.enrolIntro}</p>
      <button onClick={() => setShown(!shown)} className={primary}>
        {shown ? text.users.enrolHide : text.users.enrolShow}
      </button>
      {shown && (
        <dl className="space-y-2">
          <div>
            <dt className="font-medium">{text.users.enrolSecret}</dt>
            <dd className="font-mono break-all">{enrolment.secret}</dd>
          </div>
          <div>
            <dt className="font-medium">{text.users.enrolLink}</dt>
            <dd className="font-mono break-all">{enrolment.link}</dd>
          </div>
        </dl>
      )}
      {closing ? (
        <Confirm
          title={text.users.enrolCloseTitle}
          body={text.users.enrolCloseBody}
          keep={text.users.enrolCloseKeep}
          yes={text.users.enrolCloseYes}
          onKeep={() => {
            setClosing(false);
            focus.focusAfterRender("close");
          }}
          onYes={onClose}
          keepRef={focus.register("keep")}
        />
      ) : (
        <div>
          <button
            ref={focus.register("close")}
            onClick={() => {
              setClosing(true);
              focus.focusAfterRender("keep"); // never the button that removes the secret
            }}
            className={secondary}
          >
            {text.users.enrolClose}
          </button>
        </div>
      )}
    </section>
  );
}

// The words of each change to an account: its opener, confirm step and result (admin-text.json).
const wordsOf = (kind, to) => (kind === "role" ? (to === "admin" ? "toAdmin" : "toStaff") : to ? "turnOn" : "turnOff");
const bodyOf = (words, user) =>
  (!user.active && text.users[`${words}BodyOff`]) || (user.locked && text.users[`${words}BodyLocked`]) || text.users[`${words}Body`];
// Whether an open question still has something to change: another admin may have done it meanwhile.
const applies = ({ kind, to }, user) => (kind === "unlock" ? user.locked : kind === "role" ? user.role !== to : user.active !== to);

// A change of role, or turning an account off or on (PATCH /admin/users/{id}), with its confirm step.
// Only a move from admin to staff has a form: the branch. `onSave` answers false when it was refused;
// it and this move focus only while focus is still in here (`hasFocus`).
function ChangeAccount({ user, kind, to, branches, onSave, onClose }) {
  const choosing = kind === "role" && to === "staff";
  const [branchId, setBranchId] = useState("");
  const [invalid, setInvalid] = useState(null);
  const [asking, setAsking] = useState(!choosing);
  const { notify, pending } = useAdmin();
  const own = useFocusTargets(choosing ? "branch_id" : "keep"); // never the confirm action
  const box = useRef(null);
  const hasFocus = () => holdsFocus(box.current);
  const words = wordsOf(kind, to);
  const formTitle = fill(text.users.toStaffFormTitle, { email: user.email });
  const choose = (value) => {
    if (pending) return;
    setBranchId(value);
    setAsking(false);
  };
  const submit = (event) => {
    event.preventDefault();
    if (pending) return;
    const empty = branchId === "";
    setInvalid(empty ? "branch_id" : null);
    notify("error", empty ? text.users.branchFirst : ""); // an old error never stays beside the question
    setAsking(!empty);
    own.focusAfterRender(empty ? "branch_id" : "keep");
  };
  const keep = () => {
    if (!choosing) return onClose();
    setAsking(false);
    own.focusAfterRender("save");
  };
  const confirm = async () => {
    const body = kind === "active" ? { active: to } : choosing ? { role: to, branch_id: Number(branchId) } : { role: to };
    if ((await onSave(body, hasFocus)) !== false || !choosing) return;
    setAsking(false); // the form stays open with the branch that was chosen
    if (hasFocus()) own.focusAfterRender("branch_id");
  };
  return (
    <div ref={box} className={choosing ? "space-y-3 rounded border border-slate-300 bg-slate-50 p-3 break-words" : "break-words"}>
      {choosing && (
        <form aria-label={formTitle} onSubmit={submit} className="space-y-3">
          <p className="font-semibold">{formTitle}</p>
          <p>{text.users.toStaffHelp}</p>
          <Select
            id={`user-branch-${user.id}`}
            label={text.users.fieldBranch}
            empty={text.users.chooseBranch}
            options={branches.map((b) => ({ id: b.id, label: b.name }))}
            value={branchId}
            onChange={choose}
            inputRef={own.register("branch_id")}
            aria-disabled={pending}
            {...marks(invalid, "branch_id")}
          />
          {!asking && (
            <div className="flex flex-wrap gap-2">
              <button ref={own.register("save")} aria-disabled={pending} className={primary}>
                {text.common.save}
              </button>
              <button type="button" onClick={() => pending || onClose()} aria-disabled={pending} className={secondary}>
                {text.common.cancel}
              </button>
            </div>
          )}
        </form>
      )}
      {asking && (
        <Confirm
          title={fill(text.users[`${words}Title`], { email: user.email, branch: branches.find((b) => b.id === Number(branchId))?.name })}
          body={bodyOf(words, user)}
          keep={text.users[`${words}Keep`]}
          yes={text.users[`${words}Yes`]}
          onKeep={keep}
          onYes={confirm}
          keepRef={own.register("keep")}
          pending={pending}
        />
      )}
    </div>
  );
}

export default function Users() {
  const { call, notify, run, pending, headingRef, enrolment, keepEnrolment } = useAdmin();
  const [users, setUsers] = useState(null);
  const [branches, setBranches] = useState(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [stale, setStale] = useState(false); // the last refresh failed: the list is older than the last change
  const [adding, setAdding] = useState(false);
  const [open, setOpen] = useState(null); // the one open question: { id, kind: "unlock" | "role" | "active", to }
  const focus = useFocusTargets();
  const enrolHeading = useRef(null);
  const asked = useRef(0); // the number of the last list asked for: an older answer never replaces a newer one

  useEffect(() => {
    let gone = false; // the page was left before the lists came back: nothing is set
    Promise.all([call("/admin/users"), call("/admin/branches")])
      .then(([u, b]) => {
        if (gone) return;
        setBranches(b.branches);
        setUsers(u.users);
      })
      .catch(() => gone || setLoadFailed(true));
    return () => {
      gone = true;
      asked.current += 1; // a refresh still on its way is dropped too
    };
  }, [call]);

  const refresh = useCallback(async () => {
    const mine = (asked.current += 1);
    try {
      const { users: list } = await call("/admin/users");
      if (mine !== asked.current) return;
      setUsers(list);
      setStale(false);
    } catch {
      if (mine === asked.current) setStale(true);
    }
  }, [call]);

  const enrolled = enrolment?.id;
  useEffect(() => {
    if (enrolled) enrolHeading.current?.focus();
  }, [enrolled]);
  // The create's answer carries no list row, so the list is read again when the account is not in it.
  const loaded = users !== null;
  useEffect(() => {
    if (enrolled && loaded && !users.some((u) => u.id === enrolled)) refresh();
  }, [enrolled, loaded]);

  // Answers the field a refusal is about, "save" for one about no field, null once added.
  const create = (values) =>
    run(async () => {
      if (values.role === "") {
        notify("error", text.users.roleFirst);
        return "role";
      }
      const staff = values.role === "staff";
      if (staff && values.branch_id === "") {
        notify("error", text.users.branchFirst);
        return "branch_id";
      }
      const body = { role: values.role, email: values.email, password: values.password };
      if (values.name.trim() !== "") body.name = values.name;
      if (staff) body.branch_id = Number(values.branch_id);
      keepEnrolment({ waiting: true });
      try {
        const created = await call("/admin/users", { method: "POST", body });
        const email = values.email.trim();
        keepEnrolment({ id: created.user_id, email, secret: created.totp_secret, link: created.provisioning_uri });
        setAdding(false);
        notify("saved", fill(text.users.created, { email }));
        return null;
      } catch (error) {
        keepEnrolment(null);
        const { field, message } = explainCreate(error, { already_exists: text.users.emailInUse, not_found: text.create.missing });
        notify("error", message); // the form stays open with what was typed
        return error.detail?.code === "already_exists" ? "email" : (field ?? "save");
      }
    });
  const closeAdd = () => {
    setAdding(false);
    focus.focusAfterRender("add");
  };
  const closeEnrolment = () => {
    const listed = users?.some((u) => u.id === enrolment.id);
    keepEnrolment(null);
    notify("saved", ""); // "Set up its authenticator now" is no longer true
    if (loaded) focus.focusAfterRender(listed ? `h:${enrolment.id}` : "add");
    else headingRef.current?.focus();
  };

  // `hasFocus` tells whether focus is still in the question.
  const unlock = (user, hasFocus) =>
    run(async () => {
      try {
        await call(`/staff/users/${user.id}/unlock`, { method: "POST" });
        if (hasFocus()) focus.focusAfterRender(`h:${user.id}`); // the button that was used is gone
        setUsers((list) => list.map((u) => (u.id === user.id ? { ...u, locked: false } : u)));
        setOpen(null);
        notify("saved", fill(user.active ? text.users.unlocked : text.users.unlockedOff, { email: user.email }));
        refresh(); // also drops a list asked for before the unlock
      } catch (error) {
        setOpen(null);
        notify("error", explain(error));
        if (hasFocus()) focus.focusAfterRender(`unlock:${user.id}`);
      }
    });

  const savedWords = (row, words) => {
    if (words === "turnOn" && row.locked) return fill(text.users.turnOnLocked, { email: row.email });
    return fill(text.users[`${words}Saved`], { email: row.email, branch: branchOf(row)?.name });
  };
  const refusedWords = (error, toStaff) => {
    if (!(error instanceof ApiError) || error.status >= 500) return text.users.changeUnsure; // it may have been made
    const words = { forbidden: text.users.noLongerAdmin, branch_not_allowed: text.users.alreadyStaff };
    return explain(error, toStaff ? { ...words, not_found: text.users.accountOrBranchGone } : words);
  };
  // Answers false when refused. The list is read again either way: a refusal often means it is old.
  const change = (user, { kind, to }, body, hasFocus) =>
    run(async () => {
      const toStaff = kind === "role" && to === "staff";
      try {
        const row = await call(`/admin/users/${user.id}`, { method: "PATCH", body });
        if (hasFocus()) focus.focusAfterRender(`h:${user.id}`); // the button that was used is gone
        setUsers((list) => list.map((u) => (u.id === user.id ? row : u)));
        setOpen(null);
        notify("saved", savedWords(row, wordsOf(kind, to)));
        refresh(); // also drops a list asked for before the change
        return true;
      } catch (error) {
        if (error.status === 401) return false; // the session has ended
        if (!toStaff) {
          if (hasFocus()) focus.focusAfterRender(`${kind}:${user.id}`);
          setOpen(null);
        }
        notify("error", refusedWords(error, toStaff));
        refresh();
        return false;
      }
    });

  const ask = (id, kind, to) => {
    if (pending) return;
    notify("saved", ""); // an old notice never stays beside a new question
    setOpen({ id, kind, to });
    if (kind === "unlock") focus.focusAfterRender(`keep:${id}`); // never the button that unlocks
  };
  const close = () => {
    setOpen(null);
    focus.focusAfterRender(`${open.kind}:${open.id}`);
  };
  // A newer list can show the change already made. The question goes rather than turn into its opposite.
  const isOpen = (user, kind) => open?.id === user.id && open.kind === kind && applies(open, user);
  const settled = open !== null && !(users ?? []).some((u) => u.id === open.id && applies(open, u));
  useEffect(() => {
    if (!settled) return;
    if (document.activeElement === null || document.activeElement === document.body) focus.focusAfterRender(`h:${open.id}`);
    setOpen(null);
  }, [settled]);

  const branchOf = (user) => branches.find((b) => b.id === user.branch_id);
  const top = () => {
    if (enrolment?.secret) return <Enrolment enrolment={enrolment} onClose={closeEnrolment} headingRef={enrolHeading} />;
    if (!loaded) return null;
    if (adding) return <AddUserForm branches={branches} onSave={create} onCancel={closeAdd} />;
    return (
      <button ref={focus.register("add")} onClick={() => pending || setAdding(true)} aria-disabled={pending} className={primary}>
        {text.users.add}
      </button>
    );
  };

  return (
    <section className="space-y-4" aria-labelledby="users-h">
      <h1 id="users-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.users.title}
      </h1>
      <p className="text-sm text-slate-700">{text.users.intro}</p>
      {loadFailed && <p className="text-sm text-red-800">{text.common.loadFailed}</p>}
      {users === null && !loadFailed && <p className="text-sm">{text.common.loading}</p>}
      {top()}
      {stale && <p className="text-sm text-red-800">{text.users.listStale}</p>}
      <ul aria-label={text.users.listLabel} className="space-y-3">
        {(users ?? []).map((user) => (
          <li key={user.id} className="space-y-2 break-words rounded border border-slate-300 bg-white p-3 text-sm">
            <h2 ref={focus.register(`h:${user.id}`)} tabIndex={-1} className="break-words text-base font-semibold focus:outline-none">
              {user.name?.trim() || fill(text.users.noName, { email: user.email })}
            </h2>
            <p className={user.active ? "font-medium text-green-900" : "font-medium text-red-800"}>{user.active ? text.users.statusActive : text.users.statusInactive}</p>
            <p className={user.locked ? "font-medium text-amber-900" : "font-medium text-green-900"}>{user.locked ? text.users.statusLocked : text.users.statusOpen}</p>
            <p className="break-words">{fill(text.users.email, { email: user.email })}</p>
            <p>{fill(text.users.role, { role: text.users.roles[user.role] ?? text.users.roles.other })}</p>
            {branchOf(user) && <p>{fill(text.users.branch, { name: branchOf(user).name })}</p>}
            <p>{user.last_login_at ? fill(text.users.lastLogin, { when: fullWhen(user.last_login_at, branchOf(user)?.timezone) }) : text.users.neverLogin}</p>
            {user.locked && !isOpen(user, "unlock") && (
              <button ref={focus.register(`unlock:${user.id}`)} onClick={() => ask(user.id, "unlock")} aria-disabled={pending} className={`max-w-full break-words ${danger}`}>
                {fill(text.users.unlock, { email: user.email })}
              </button>
            )}
            {isOpen(user, "unlock") && (
              <Confirm
                title={fill(text.users.confirmTitle, { email: user.email })}
                body={text.users.confirmBody}
                keep={text.users.confirmKeep}
                yes={text.users.confirmYes}
                onKeep={close}
                onYes={(hasFocus) => unlock(user, hasFocus)}
                keepRef={focus.register(`keep:${user.id}`)}
                pending={pending}
              />
            )}
            {CREATE_ROLES.includes(user.role) &&
              [
                ["role", user.role === "admin" ? "staff" : "admin"],
                ["active", !user.active],
              ].map(([kind, to]) =>
                isOpen(user, kind) ? (
                  <ChangeAccount key={kind} user={user} kind={kind} to={to} branches={branches} onSave={(body, hasFocus) => change(user, { kind, to }, body, hasFocus)} onClose={close} />
                ) : (
                  <div key={kind}>
                    <button ref={focus.register(`${kind}:${user.id}`)} onClick={() => ask(user.id, kind, to)} aria-disabled={pending} className={`max-w-full break-words ${kind === "active" && !to ? danger : secondary}`}>
                      {fill(text.users[wordsOf(kind, to)], { email: user.email })}
                    </button>
                  </div>
                ),
              )}
          </li>
        ))}
      </ul>
    </section>
  );
}
