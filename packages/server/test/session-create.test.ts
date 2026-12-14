import { expect } from "bun:test"
import { Session } from "@opencode/schema/session"
import { Effect, Schema } from "effect"
import { it } from "../../core/test/lib/effect"
import { ServerFetch } from "../src/fetch"

const SessionResponse = Schema.Struct({ data: Schema.toEncoded(Session.Info) })
const SessionsResponse = Schema.Struct({ data: Schema.Array(Schema.toEncoded(Session.Info)) })

it.live("concurrent clients converge on one permanent chat across directories and IDs", () =>
  Effect.gen(function* () {
    const handler = yield* ServerFetch.make({
      app: { version: "test" },
      database: { path: ":memory:" },
      fs: { filewatcher: false },
    })
    const create = (body: unknown) =>
      Effect.promise(async () => {
        const response = await handler(
          new Request("http://opencode.local/api/session", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify(body),
          }),
        )
        expect(response.status).toBe(200)
        return Schema.decodeUnknownSync(SessionResponse)(await response.json()).data
      })
    const calls = yield* Effect.all([create({ title: "First" }), create({ id: Session.ID.create() })], { concurrency: 2 })
    const parent = calls[0]
    expect(calls[1].id).toBe(parent.id)
    const again = yield* create({ location: { directory: "/unused" } })
    expect(again).toEqual(parent)
    const response = yield* Effect.promise(() => handler(new Request("http://opencode.local/api/session")))
    expect(response.status).toBe(200)
    const chats = Schema.decodeUnknownSync(SessionsResponse)(yield* Effect.promise(() => response.json()))
    expect(chats.data.map((session) => session.id)).toEqual([parent.id])
    const fork = yield* Effect.promise(() => handler(new Request(`http://opencode.local/api/session/${parent.id}/fork`, {
      method: "POST", headers: { "content-type": "application/json" }, body: "{}",
    })))
    expect(fork.status).toBe(400)
    const remove = yield* Effect.promise(() => handler(new Request(`http://opencode.local/api/session/${parent.id}`, { method: "DELETE" })))
    expect(remove.status).toBe(404)
    expect((yield* create({})).id).toBe(parent.id)
  }).pipe(Effect.scoped),
)

it.live("returns not found when creating a child of a missing session", () =>
  Effect.gen(function* () {
    const handler = yield* ServerFetch.make({
      app: { version: "test" },
      database: { path: ":memory:" },
      fs: { filewatcher: false },
    })
    const parentID = Session.ID.create()
    const response = yield* Effect.promise(() =>
      handler(
        new Request("http://opencode.local/api/session", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ parentID, title: "Child" }),
        }),
      ),
    )
    expect(response.status).toBe(404)
    expect(yield* Effect.promise(() => response.json())).toMatchObject({
      _tag: "SessionNotFoundError",
      sessionID: parentID,
    })
  }).pipe(Effect.scoped),
)
