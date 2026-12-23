/*
 * The demo (2026-12-23): somebody who came from Root's demo is signed in here as the Super Admin of a made-up Media ERP.
 * Same website; their sign-in says "demo", and everything the app asks then goes to the demo inside the API
 * (backend/app/demo) instead of the live one. Read from the sign-in on every call, so a page can never be left asking
 * the wrong one. The live API refuses a demo sign-in, and the demo refuses a live one.
 */
import { toast } from "sonner";

export const LIVE_BASE = "/api/v1";
export const DEMO_BASE = `${LIVE_BASE}/in-demo`;

export function isDemoToken(token: string | null | undefined): boolean {
  if (!token) return false;
  try {
    const part = token.split(".")[1] ?? "";
    return JSON.parse(atob(part.replace(/-/g, "+").replace(/_/g, "/"))).demo === true;
  } catch {
    return false;
  }
}

/** Is whoever is signed in on this browser a demo visitor. */
export const inDemo = (): boolean =>
  typeof window !== "undefined" && isDemoToken(localStorage.getItem("access_token"));

/** Where this person's calls go: the live API, or the demo. */
export const apiBase = (): string => (inDemo() ? DEMO_BASE : LIVE_BASE);

/** The same for an address written out in full ("/api/v1/…"). */
export const apiPath = (path: string): string =>
  path.startsWith(`${LIVE_BASE}/`) ? apiBase() + path.slice(LIVE_BASE.length) : path;

export const sayDemo = () => toast.info("This is a demo, so it doesn't open or connect to other systems.");

/** What this browser keeps of its own for a page: the demo's is apart from the person's real one. */
export const localKey = (key: string): string => (inDemo() ? `demo-${key}` : key);

/** The media calendar keeps meetings and shoots in the browser, so the demo's made-up ones start here. */
export function demoCalendar(key: string): unknown[] {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  const on = (day: number) => `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(day)}`;
  const team = (n: number) => `6a000d00000000000000000${n}`;
  const today = now.getDate();
  if (key === "media-meetings") {
    return ([
      [today, "Weekly planning", "What each team ships this week.", "10:00", 1],
      [4, "Halden Fitness Club: monthly review", "Last month's results and the next offer.", "11:30", 1],
      [11, "Content calendar", "Agree the posts for the coming two weeks.", "15:00", 5],
      [18, "Creative review", "Which ads are tired and what replaces them.", "12:00", 4],
      [25, "Wrenfield Tutors: exam season", "Plan the campaign with the client.", "16:00", 1],
    ] as const).map(([day, meet_name, description, schedule_time, n], i) => ({
      id: `m${i}`, meet_name, description, team_ids: [team(n)], member_ids: [], meet_link: "",
      schedule_date: on(day), schedule_time, created_at: now.toISOString(),
    }));
  }
  if (key === "media-shootings") {
    return ([
      [today, "Studio reels", "Six short reels in one sitting.", "Studio 2", "14:00"],
      [8, "Client film day", "Interviews and cutaways at the client's.", "Halden Fitness Club", "09:30"],
      [21, "Product photos", "Clean shots for the new catalogue.", "Studio 1", "11:00"],
    ] as const).map(([day, shoot_name, description, location, schedule_time], i) => ({
      id: `s${i}`, shoot_name, description, location, team_id: team(3), member_ids: [],
      schedule_date: on(day), schedule_time, equipment: "Camera, two lights, lapel mics", dependencies: "Script approved", created_at: now.toISOString(),
    }));
  }
  return [];
}

/** After a sign-in from Root's demo: nothing left over from the last visit. */
export function clearDemoLeftovers(): void {
  for (const key of ["media-meetings", "media-shootings"]) localStorage.removeItem(`demo-${key}`);
}
