import legal from "../legal-text.json";

export default function Notice({ heading }) {
  return (
    <article className="space-y-3 text-sm">
      <h1 ref={heading} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {legal.notice.title}
      </h1>
      {legal.notice.paragraphs.map((p) => (
        <p key={p}>{p}</p>
      ))}
      <h2 className="pt-2 text-base font-semibold">{legal.complaint.title}</h2>
      <p>{legal.complaint.contact}</p>
    </article>
  );
}
