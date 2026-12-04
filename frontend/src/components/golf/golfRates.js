export function greenFee(course, player) {
  if (player?.member_tier === 'member' && course?.member_green_fee != null) {
    return Number(course.member_green_fee);
  }
  return Number(course?.green_fee ?? 0);
}
