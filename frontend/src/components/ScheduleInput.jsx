import { Input } from '@/components/ui/input';

export default function ScheduleInput({ value, onValueChange, ...props }) {
  const display = value || '';
  const read = event => {
    if (event.currentTarget.value !== display) onValueChange(event.currentTarget.value);
  };
  return <Input {...props} value={display} onInput={read} onChange={read} onBlur={read} />;
}
