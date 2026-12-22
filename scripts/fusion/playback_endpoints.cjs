// Use the user's WebEditor decoder, bundled under the run directory.
const {resolve} = require("node:path");
const fs = require("node:fs");
const {decodeTraj,poseAtFrame} = require(resolve(process.argv[2]));
const files = JSON.parse(fs.readFileSync(0,"utf8"));
for (const file of files) {
  try {
    const data = fs.readFileSync(file);
    const movie = decodeTraj(data.buffer.slice(data.byteOffset,data.byteOffset+data.byteLength));
    const tracks = movie.objects.map(obj=>({
      id:obj.objectId, parent:obj.parentId, kind:obj.trackType,
      dimensions:obj.poseDim,
      first:Array.from(poseAtFrame(obj,0)),
      last:Array.from(poseAtFrame(obj,movie.totalFrames-1)),
    }));
    console.log(JSON.stringify({file,version:movie.version, fps:movie.fps, frames:movie.totalFrames,
                                steps:movie.steps,tracks}));
  } catch (error) {
    console.log(JSON.stringify({file,error:String(error).slice(0,300)}));
  }
}
