db.getSiblingDB("hotel_pms").createUser({
    user: "pms",
    pwd: process.env.MONGO_APP_PASSWORD,
    roles: [{ role: "readWrite", db: "hotel_pms" }],
});
