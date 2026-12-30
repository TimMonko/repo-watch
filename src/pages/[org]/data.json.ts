// What the page was built from, for anything else that wants it.
import { type CollectionEntry, getCollection } from "astro:content";

export async function getStaticPaths() {
  const orgs = await getCollection("orgs");
  return orgs.map(({ data }) => ({ params: { org: data.org }, props: data }));
}

export function GET({ props }: { props: CollectionEntry<"orgs">["data"] }) {
  return Response.json(props);
}
