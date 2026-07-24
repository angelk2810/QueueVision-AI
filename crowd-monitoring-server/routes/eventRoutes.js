const express = require("express");
const router = express.Router();
const { createEvent } = require("../server/controllers/eventController");

router.post("/", createEvent);

module.exports = router;
