import { parseReferences, verifyBatch, type ParsedReference, type VerifyOptions } from "@/lib/engine";

export const runtime = "nodejs";
export const maxDuration = 600;

/** SSE 流式核查：log / progress / result / done 事件实时推送。 */
export async function POST(req: Request) {
  const body = (await req.json()) as {
    text?: string;
    refs?: ParsedReference[];
    options?: VerifyOptions;
  };
  const refs = body.refs?.length ? body.refs : parseReferences(body.text ?? "");
  const encoder = new TextEncoder();
  const stream = new ReadableStream({
    async start(controller) {
      const send = (event: string, data: unknown) =>
        controller.enqueue(
          encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
        );
      try {
        const results = await verifyBatch(
          refs,
          { ...body.options, signal: req.signal },
          (line) => send("log", { line }),
          (p) => send("progress", p),
        );
        send("result", { results });
      } catch (e) {
        send("error", { message: e instanceof Error ? e.message : String(e) });
      } finally {
        send("done", {});
        controller.close();
      }
    },
  });
  return new Response(stream, {
    headers: {
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-cache, no-transform",
      Connection: "keep-alive",
    },
  });
}
