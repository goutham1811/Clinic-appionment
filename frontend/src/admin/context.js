import { createContext, useContext } from "react";

// What the shell gives every page: `call` (an API request with the session), `notify` (the live
// regions), `run` (one action at a time), `headingRef` (the page's h1, focused on arrival).
export const AdminContext = createContext(null);
export const useAdmin = () => useContext(AdminContext);
