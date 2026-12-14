import { NextResponse } from "next/server";
import { parseReferences } from "@/lib/engine";
export async function POST(req: Request) {
  const { text } = (await req.json()) as { text?: string };
  return NextResponse.json({ refs: parseReferences(text ?? "") });
}
