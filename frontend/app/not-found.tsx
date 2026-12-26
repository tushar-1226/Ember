import { EmberFault } from "@/components/ember-fault";

export default function NotFound() {
  return (
    <EmberFault
      label="Not here"
      title="Nothing to remember here"
      body="This page doesn't exist, or it was moved or deleted."
    />
  );
}
