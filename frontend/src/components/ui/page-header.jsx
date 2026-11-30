import { cn } from '@/lib/utils';

export function PageHeader({
  icon: Icon,
  title,
  subtitle,
  actions,
  iconClassName,
  className,
  ...rest
}) {
  return (
    <div
      className={cn(
        'mb-5 flex min-w-0 flex-col gap-3 sm:flex-row sm:items-start sm:justify-between',
        className,
      )}
      {...rest}
    >
      <div className="flex items-start gap-3 min-w-0">
        {Icon && (
          <div className="mt-0.5 grid size-10 shrink-0 place-items-center rounded-lg bg-muted">
            <Icon aria-hidden="true" className={cn('size-5 text-foreground', iconClassName)} />
          </div>
        )}
        <div className="min-w-0">
          <h1 className="break-words text-2xl font-bold leading-tight text-foreground">{title}</h1>
          {subtitle && (
            <p className="mt-1 break-words text-sm text-muted-foreground">{subtitle}</p>
          )}
        </div>
      </div>
      {actions && (
        <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2 sm:max-w-[60%] sm:justify-end">{actions}</div>
      )}
    </div>
  );
}

export default PageHeader;
