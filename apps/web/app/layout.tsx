import './globals.css';
import type { ReactNode } from 'react';

export const metadata = {
  title: 'AI Trading Command Center',
  description: 'Dual-market automated trading control dashboard',
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return <html lang="en"><body>{children}</body></html>;
}
