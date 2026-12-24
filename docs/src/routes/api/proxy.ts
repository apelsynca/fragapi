import { openapi } from "@/lib/openapi";
import { createFileRoute } from "@tanstack/react-router";

const proxy = openapi.createProxy({
  allowedOrigins: [
    "https://api.fragapi.com",
    "https://sandbox-api.fragapi.com",
  ],
});

export const Route = createFileRoute("/api/proxy")({
  server: {
    handlers: {
      ANY: async ({ request }) => {
        return proxy.handle(request);
      },
    },
  },
});
