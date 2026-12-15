type Message = {
  id: string
  type: string
  finish?: string
  metadata?: Readonly<Record<string, unknown>>
}

function origin(value: unknown) {
  if (!value || typeof value !== "object") return
  const { senderID, route, chatKind, isOwner } = value as Record<string, unknown>
  if (typeof senderID !== "number" || !Number.isSafeInteger(senderID) || senderID <= 0) return
  if (typeof route !== "string" || !/^-?\d+:\d+$/.test(route)) return
  if (chatKind !== "private" && chatKind !== "group" && chatKind !== "supergroup") return
  if (chatKind === "private" && route !== `${senderID}:0`) return
  if (typeof isOwner !== "boolean") return
  return { senderID, route, chatKind, isOwner }
}

// Bind to the invoking assistant turn, never to the newest queued Telegram update.
export function delegation(messages: readonly Message[], assistantID: string, nested: boolean) {
  const end = messages.findIndex((m) => m.type === "assistant" && m.id === assistantID)
  if (end < 1) return
  const source = messages
    .slice(0, end)
    .findLast(
      (m) =>
        m.type === "user" ||
      (m.type === "synthetic" && m.metadata?.source !== "shell" && m.metadata?.notice !== "restart") ||
        (m.type === "assistant" && m.finish === "stop"),
    )
  if (source?.type !== "user") return
  const meta = source.metadata
  if (nested) return origin(meta?.candyDelegation)
  const author = origin(meta?.candyTelegramOrigin)
  if (author && meta?.senderID === author.senderID && meta.candyTelegramRoute === author.route) return author
}

export function compatible(binding: unknown, author: ReturnType<typeof delegation>) {
  if (binding === undefined || binding === null) return !author
  const previous = origin(binding)
  return (
    !!previous &&
    !!author &&
    previous.senderID === author.senderID &&
    previous.route === author.route &&
    previous.chatKind === author.chatKind &&
    previous.isOwner === author.isOwner
  )
}
