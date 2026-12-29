import { createContext, useContext } from "react";
import { api } from "./api.js";

// The API call the staff screens use. The shell gives one bound to the signed-in session, so a screen
// never sends with the next user's.
export const ApiContext = createContext(api);
export const useApi = () => useContext(ApiContext);
