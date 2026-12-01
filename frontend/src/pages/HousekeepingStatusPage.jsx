
import HousekeepingRoomGrid from '@/components/pms/HousekeepingRoomGrid';

const HousekeepingStatusPage = ({ user, tenant, onLogout }) => {
  return (
    <>
      <HousekeepingRoomGrid embedded={false} user={user} />
    </>
  );
};

export default HousekeepingStatusPage;
