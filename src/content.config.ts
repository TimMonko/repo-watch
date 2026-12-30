// One entry per org: data/<org>.json, written by scripts/collect.py. Astro
// checks each file against this schema, so a mismatch stops the build.
import { defineCollection } from "astro:content";
import { glob } from "astro/loaders";
import { z } from "astro/zod";

const day = z.iso.date();
const time = z.iso.datetime({ offset: true });

const flag = z.object({
  kind: z.enum(["release", "pins", "conda", "ci", "approved", "waiting", "bugs"]),
  text: z.string(),
  url: z.url(),
  since: day.nullable(),
  /** When repo-watch first showed it; null if it was there from the start. */
  first_seen: time.nullable(),
  links: z.array(z.object({ title: z.string(), url: z.string().nullable(), date: day.optional() })),
});

const repo = z.object({
  name: z.string(),
  url: z.url(),
  status: z.string(),
  tag: z.string().nullable(),
  pypi: z.object({ name: z.string(), version: z.string(), date: day }).nullable(),
  conda: z.string().nullable(),
  /** When PyPI got the first release conda-forge lacks, if it is behind. */
  conda_behind: day.nullable(),
  unreleased: z.number().nullable(),
  compare_url: z.string(),
  merged: day.nullable(),
  /** PRs by people merged in the last 90 days. */
  recent: z.number(),
  issues: z.number(),
  pulls: z.number(),
  ci: z.string().nullable(),
  flags: z.array(flag),
});

/** Something from the last two weeks, newest first. */
const news = z.object({
  at: time,
  kind: z.enum(["issue", "pull", "release", "flag"]),
  repo: z.string(),
  title: z.string(),
  url: z.url(),
});

const org = z.object({
  org: z.string(),
  generated: time,
  today: day,
  links: z.record(z.string(), z.url()),
  milestone: z.object({ title: z.string(), due: day, open: z.number(), url: z.url(), days: z.number() }).nullable(),
  release_window: z.boolean(),
  new: z.array(news),
  repos: z.array(repo),
});

export type Flag = z.infer<typeof flag>;
export type Repo = z.infer<typeof repo>;
export type Org = z.infer<typeof org>;

export const collections = {
  orgs: defineCollection({ loader: glob({ pattern: "*.json", base: "./data" }), schema: org }),
};
