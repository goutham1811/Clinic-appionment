import { Component } from "react";
import OtpStep from "../chat/OtpStep.jsx";
import text from "./app-text.json";
import { primary } from "../admin/ui.jsx";

const link = "inline-flex min-h-11 items-center font-medium text-accent underline focus:outline-2 focus:outline-offset-2 focus:outline-accent";
const card = "space-y-3 rounded-lg border border-line bg-white p-4";

export const Heading = ({ children }) => <h1 className="text-xl font-semibold text-nav">{children}</h1>;

const Page = ({ title, children }) => (
  <div className="mx-auto max-w-2xl space-y-4">
    <Heading>{title}</Heading>
    {children}
  </div>
);

export const Message = ({ title, children }) => (
  <Page title={title}>
    <div className={card}>
      <p>{children}</p>
    </div>
  </Page>
);

// In a new tab, because leaving this page signs the user out: the session is in memory only.
const OldPage = ({ href, children }) => (
  <p>
    <a href={href} target="_blank" rel="noopener" aria-describedby="new-tab" className={link}>
      {children}
    </a>{" "}
    <span id="new-tab" className="text-sm">
      {text.links.newTab}
    </span>
  </p>
);

export const PatientChat = ({ title, signedIn }) => (
  <Page title={title}>
    <div className={card}>
      <p>{text.chat.body}</p>
      {signedIn && <p>{text.chat.again}</p>}
      <OldPage href="/chat.html">{text.chat.open}</OldPage>
    </div>
    {!signedIn && (
      <div className={card}>
        <p>{text.chat.account}</p>
        <p className="flex flex-wrap gap-x-6">
          <a href="#/sign-in/patient" className={link}>
            {text.signIn.patient}
          </a>
          <a href="#/sign-in/staff" className={link}>
            {text.signIn.staff}
          </a>
        </p>
      </div>
    )}
  </Page>
);

// Where the work can be done today, for the screens whose own page already exists.
const UNTIL_THEN = {
  "patient/appointments": { words: text.links.chat, href: "/chat.html", label: text.links.chatLink },
  "patient/privacy": { words: text.links.privacy, href: "/privacy.html", label: text.links.privacyLink },
  "staff/privacy": { words: text.links.privacy, href: "/privacy.html#/notice", label: text.links.privacyLink },
};

export function ComingSoon({ screen }) {
  const old = UNTIL_THEN[screen.path];
  return (
    <Page title={screen.title}>
      <div className={card}>
        <p className="font-semibold">{text.soon.title}</p>
        <p>{text.soon.body}</p>
        {old && (
          <>
            <p>{old.words}</p>
            <OldPage href={old.href}>{old.label}</OldPage>
          </>
        )}
      </div>
    </Page>
  );
}

export const SwitchUser = ({ role, onSwitch }) => (
  <Page title={text.switchUser.title}>
    <div className={card}>
      <p className="font-semibold">{text.profile[role]}</p>
      <p>{text.switchUser.body}</p>
      <button onClick={onSwitch} className={primary}>
        {text.switchUser.submit}
      </button>
    </div>
  </Page>
);

export const SignInPage = ({ title, children }) => (
  <div className="mx-auto max-w-sm space-y-4">
    <Heading>{title}</Heading>
    {children}
  </div>
);

export const PatientSignIn = ({ onSignedIn }) => <OtpStep onVerified={onSignedIn} prompt={text.signIn.patientPrompt} />;

// An area is loaded on demand, so a lost connection or a new release can make the load fail.
export class AreaBoundary extends Component {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    if (!this.props.title) return null;
    return (
      <Page title={this.props.title}>
        <p role="alert" className={card}>
          {text.shell.loadFailed}
        </p>
      </Page>
    );
  }
}
