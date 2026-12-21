import text from "./admin-text.json";

export default text;

// "Edit {name}" with the name put in. The words stay in admin-text.json.
export const fill = (template, values) => template.replace(/\{(\w+)\}/g, (_, key) => String(values[key] ?? ""));
