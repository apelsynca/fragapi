import { Card, CardContent, CardHeader } from '../ui/card'
import { Skeleton } from '../ui/skeleton'

const SkeletonCard = ({ withButton = false }: { withButton?: boolean }) => {
  return (
    <Card className="w-full h-full">
      <CardHeader className="grid auto-rows-min grid-rows-[auto_auto] items-start gap-2 px-6 has-data-[slot=card-action]:grid-cols-[1fr_auto]">
        <Skeleton className="w-16 h-4 mb-2" />
        <Skeleton className="w-24 h-6 mb-1" />
      </CardHeader>
      <CardContent className="px-6">
        {withButton ? (
          <Skeleton className="w-full h-7" />
        ) : (
          <Skeleton className="w-1/2 h-3" />
        )}
      </CardContent>
    </Card>
  )
}

export default function DashboardStatsSkeleton() {
  return (
    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
      <SkeletonCard withButton />
      <SkeletonCard />
      <SkeletonCard />
      <SkeletonCard />
    </div>
  )
}
