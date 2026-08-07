import type { Metadata, Viewport } from "next";
import "./globals.css";
import "./design.css";
import Providers from "./providers";
import AppShell from "./component/layout/AppShell";

export const metadata: Metadata = {
  title: "InsightX — Bank Intelligence",
  description: "AI-powered banking insights",
};

/**
 * Next.js already emits `width=device-width, initial-scale=1` by default, so
 * width/initialScale are declared here only to make the app's contract
 * explicit rather than implicit.
 *
 * `interactiveWidget: 'resizes-content'` is the part that actually changes
 * behaviour, and it exists for the chat page specifically. The app shell is
 * `height: 100dvh` with the composer pinned below a scrolling transcript. By
 * default the virtual keyboard only shrinks the VISUAL viewport, so the
 * layout stays full-height and the composer ends up underneath the keyboard —
 * you cannot see what you are typing. `resizes-content` shrinks the layout
 * viewport too, so 100dvh contracts and the composer stays above the keyboard.
 *
 * NOT setting maximumScale/userScalable: disabling pinch-zoom fails WCAG
 * 1.4.4, and this app shows dense tables that users legitimately zoom into.
 */
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  interactiveWidget: "resizes-content",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="h-full">
      <body className="min-h-full">
        <Providers>
          <AppShell>{children}</AppShell>
        </Providers>
      </body>
    </html>
  );
}
