import { createFileRoute } from '@tanstack/react-router'
import Landing from '#/components/Landing'
import { ThemeProvider } from '#/components/theme-provider'
import { statsTotalsOptions } from '#/lib/queries'

export const Route = createFileRoute('/')({
  loader: ({ context }) =>
    context.queryClient.ensureQueryData(statsTotalsOptions()),
  component: () => <IndexRoute />,
})

function IndexRoute() {
  const context = Route.useRouteContext()

  return (
    <ThemeProvider defaultTheme="dark" storageKey="landing-theme">
      <Landing toPanel={context.token ? true : false} />
    </ThemeProvider>
  )
}
