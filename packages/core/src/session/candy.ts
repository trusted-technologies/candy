import { Session } from "@opencode/schema/session"

// Server-owned identity. An installation can adopt an existing root once
// without rewriting its event stream, messages, attachments or tool history.
export const candySession = Session.ID.make(process.env.CANDY_SESSION_ID || "ses_candy")
