import type { Metadata } from "next";
import "./globals.css";
export const metadata: Metadata = {
  title: "引真 RefCheck · 参考文献核查",
  description: "粘贴即查真伪与字段错误，给 DOI 和修正版。本地优先，无账号，无遥测。",
};
export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN" suppressHydrationWarning>
      <body>{children}</body>
    </html>
  );
}
