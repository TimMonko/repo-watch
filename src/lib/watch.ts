import type { Flag, Repo } from "../content.config";

/** The sections of a page, in order. */
const SECTIONS: { kind: Flag["kind"]; title: string; short: string }[] = [
  { kind: "release", title: "Needs a release", short: "to release" },
  { kind: "pins", title: "Version ranges out of date", short: "with old version ranges" },
  { kind: "conda", title: "Behind on conda-forge", short: "behind on conda-forge" },
  { kind: "ci", title: "CI failing on the default branch", short: "failing CI" },
  { kind: "approved", title: "Approved but not merged", short: "with approved PRs" },
  { kind: "waiting", title: "Someone is waiting on a reply", short: "with people waiting" },
  { kind: "bugs", title: "Open bugs", short: "with open bugs" },
];

export interface Item {
  repo: Repo;
  flag: Flag;
}

/** One kind of flag across the repos, oldest first, then those without a date. */
function itemsOf(repos: Repo[], kind: Flag["kind"]): Item[] {
  return repos
    .flatMap((repo) => repo.flags.filter((flag) => flag.kind === kind).map((flag) => ({ repo, flag })))
    .sort((a, b) => (a.flag.since ?? "9999").localeCompare(b.flag.since ?? "9999"));
}

/** Everything flagged in the Backlog repos. */
export function backlogOf(repos: Repo[]): Item[] {
  const backlog = repos.filter((repo) => repo.status === "Backlog");
  return SECTIONS.flatMap((section) => itemsOf(backlog, section.kind));
}

/** The sections an org has something in; Backlog repos are set apart. */
export function sectionsOf(repos: Repo[]) {
  const current = repos.filter((repo) => repo.status !== "Backlog");
  return SECTIONS.map((section) => ({ ...section, items: itemsOf(current, section.kind) })).filter(
    (section) => section.items.length,
  );
}

/** How long before `today` a date was: "12 days", "8 months", "3 years". */
export function age(date: string, today: string): string {
  const days = Math.round((Date.parse(today) - Date.parse(date)) / 86_400_000);
  const [count, unit] =
    days < 60 ? [days, "day"] : days < 730 ? [Math.floor(days / 30.4), "month"] : [Math.floor(days / 365.25), "year"];
  return `${count} ${unit}${count === 1 ? "" : "s"}`;
}

/** A path inside the site, under its base path. */
export function href(path = ""): string {
  return import.meta.env.BASE_URL.replace(/\/?$/, "/") + path;
}
