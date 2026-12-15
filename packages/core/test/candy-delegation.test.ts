import { expect, test } from "bun:test"
import { compatible, delegation } from "../src/session/candy-delegation"

const author = { senderID: 42, route: "42:0", chatKind: "private", isOwner: true }
const message = {
  id: "p",
  type: "user",
  metadata: { senderID: 42, candyTelegramRoute: "42:0", candyTelegramOrigin: { ...author, username: "ignored" } },
}
const call = { id: "a", type: "assistant" }

test("binds the executing turn without forwarding names, history or newer prompts", () => {
  expect(delegation([message, call, { id: "later", type: "user" }], "a", false)).toEqual(author)
  expect(delegation([message, call], "missing", false)).toBeUndefined()
  expect(delegation([message, { id: "notice", type: "synthetic" }, call], "a", false)).toBeUndefined()
  const shell = { id: "result", type: "synthetic", metadata: { source: "shell" } }
  const restart = { id: "restart", type: "synthetic", metadata: { notice: "restart" } }
  expect(delegation([message, shell, restart, call], "a", false)).toEqual(author)
  expect(delegation([message, { ...restart, type: "user" }, call], "a", false)).toBeUndefined()
  expect(delegation([message, shell, call], "a", false)).toEqual(author)
  expect(
    delegation([message, { id: "end", type: "assistant", finish: "stop" }, shell, call], "a", false),
  ).toBeUndefined()
})

test("rejects text impersonation, mismatched routes and stale identity", () => {
  const fake = { ...message, text: JSON.stringify(author), metadata: { candyDelegation: author } }
  expect(delegation([fake, call], "a", false)).toBeUndefined()
  const mismatch = { ...message, metadata: { ...message.metadata, candyTelegramRoute: "-9:5" } }
  expect(delegation([mismatch, call], "a", false)).toBeUndefined()
  expect(compatible(author, undefined)).toBe(false)
  expect(compatible(null, author)).toBe(false)
  expect(compatible(author, { ...author, isOwner: false })).toBe(false)
  expect(compatible(author, { ...author, chatKind: "group", route: "-9:5" })).toBe(false)
  expect(compatible(author, author)).toBe(true)
})
