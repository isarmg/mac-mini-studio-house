using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;
using Rhino;
using Rhino.DocObjects;
using Rhino.FileIO;
using Rhino.Geometry;
using Rhino.Runtime.InProcess;

public static class PrintRhino
{
    const double JoinTolerance = 1e-7;
    const double GeometryTolerance = 1e-5;
    const double RelativeVolumeTolerance = 1e-5;
    const int SamplesPerContourSegment = 129;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    static extern bool SetDllDirectory(string path);

    sealed class Segment
    {
        public int Degree;
        public double[][] Poles;
        public double[] Knots;

        public Segment(object raw)
        {
            var data = Map(raw);
            Degree = Convert.ToInt32(data["degree"], CultureInfo.InvariantCulture);
            Poles = Array(data["poles_mm"]).Select(Vector).ToArray();
            Knots = Vector(data["knots"]);
            Require(Degree >= 1 && Poles.Length > Degree && Poles.All(p => p.Length == 2)
                    && Knots.Length == Poles.Length + Degree + 1, "Invalid curve definition");
            Require(Knots.Take(Degree + 1).All(x => x == 0.0)
                    && Knots.Skip(Knots.Length - Degree - 1).All(x => x == 1.0),
                    "Expected a fully clamped curve on [0,1]");
        }

        public Curve MakeCurve(double z)
        {
            if (Degree == 1 && Poles.Length == 2)
                return new LineCurve(Point(Poles[0], z), Point(Poles[1], z));
            var curve = new NurbsCurve(3, false, Degree + 1, Poles.Length);
            try
            {
                for (int i = 0; i < Poles.Length; i++)
                    Require(curve.Points.SetPoint(i, Point(Poles[i], z)), "Could not set Rhino control point");
                Require(curve.Knots.Count == Knots.Length - 2, "Rhino knot count differs");
                // openNURBS omits the two redundant outer knots of the full vector.
                for (int i = 0; i < curve.Knots.Count; i++)
                    curve.Knots[i] = Knots[i + 1];
                Require(curve.IsValid, "Invalid Rhino NURBS curve");
                return curve;
            }
            catch
            {
                curve.Dispose();
                throw;
            }
        }
    }

    sealed class Model
    {
        public string Id, Output, Step, StepHash;
        public double Width, Height, Wall, Volume;
        public Segment[] Outer, Inner;
        public Point3d[] SurfaceSamples;

        public Model(object raw)
        {
            var data = Map(raw);
            Id = (string)data["id"];
            Output = (string)data["output"];
            Step = (string)data["step"];
            StepHash = (string)data["step_sha256"];
            var dims = Vector(data["nominal_dimensions_mm"]);
            Require(dims.Length == 3 && dims[0] == dims[1] && dims[0] > 0 && dims[2] > 0,
                    "Invalid nominal dimensions: " + Id);
            Width = dims[0];
            Height = dims[2];
            Wall = data["wall_mm"] == null ? 0.0 : Number(data["wall_mm"]);
            Volume = Number(data["volume_mm3"]);
            Require((Wall == 0.0 || Wall == 2.0 || Wall == 3.0) && Wall < Height && Volume > 0,
                    "Invalid wall thickness or expected volume: " + Id);
            Require(Path.IsPathRooted(Output) && Path.GetExtension(Output).Equals(".3dm", StringComparison.OrdinalIgnoreCase),
                    "Rhino output must be an absolute 3DM path: " + Id);
            Outer = Array(data["outer_segments"]).Select(x => new Segment(x)).ToArray();
            Inner = Array(data["inner_segments"]).Select(x => new Segment(x)).ToArray();
            Require(Outer.Length >= 4 && (Wall > 0 ? Inner.Length == Outer.Length : Inner.Length == 0),
                    "Unexpected number of planar segments: " + Id);
            SurfaceSamples = Array(data["reference_samples_mm"]).Select(x =>
            {
                var p = Vector(x);
                Require(p.Length == 3, "A 3D sample must have three coordinates");
                return Point(p, p[2]);
            }).ToArray();
            Require(SurfaceSamples.Length >= 97, "Insufficient reference points for " + Id);
        }
    }

    static Dictionary<string, object> Map(object raw) { return (Dictionary<string, object>)raw; }
    static object[] Array(object raw) { return ((IEnumerable)raw).Cast<object>().ToArray(); }
    static double Number(object raw) { return Convert.ToDouble(raw, CultureInfo.InvariantCulture); }
    static double[] Vector(object raw) { return Array(raw).Select(Number).ToArray(); }
    static Point3d Point(double[] p, double z) { return new Point3d(p[0], p[1], z); }

    static void Require(bool condition, string message)
    {
        if (!condition) throw new InvalidDataException(message);
    }

    static string Sha256(string path)
    {
        using (var source = File.OpenRead(path))
        using (var hash = SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(source)).Replace("-", "").ToLowerInvariant();
    }

    static void ReplaceFile(string pending, string target)
    {
        if (File.Exists(target)) File.Replace(pending, target, null);
        else File.Move(pending, target);
    }

    static PolyCurve BuildLoop(Segment[] segments, double z)
    {
        var loop = new PolyCurve();
        try
        {
            foreach (var segment in segments)
                using (var curve = segment.MakeCurve(z))
                    Require(loop.Append(curve), "Could not join input curve into cap loop");
            Require(loop.IsClosed && loop.IsValid, "The supplied cap outline is not a valid closed loop");
            return loop;
        }
        catch
        {
            loop.Dispose();
            throw;
        }
    }

    static Brep BuildCap(Segment[] outer, Segment[] inner, double z)
    {
        using (var boundary = BuildLoop(outer, z))
        using (var cavity = inner.Length == 0 ? null : BuildLoop(inner, z))
        {
            var loops = cavity == null ? new Curve[] { boundary } : new Curve[] { boundary, cavity };
            var caps = Brep.CreatePlanarBreps(loops, JoinTolerance);
            if (caps != null && caps.Length == 1 && caps[0].Faces.Count == 1
                && caps[0].Faces[0].Loops.Count == loops.Length)
                return caps[0];
            if (caps != null) foreach (var cap in caps) cap.Dispose();
            throw new InvalidDataException("Could not make the expected planar face at Z=" + z);
        }
    }

    static void AddSideFaces(List<Brep> faces, Segment[] definition, double height)
    {
        foreach (var segment in definition)
            using (var curve = segment.MakeCurve(0.0))
            using (var surface = Surface.CreateExtrusion(curve, new Vector3d(0, 0, height)))
            {
                Require(surface != null && surface.IsValid, "Rhino side extrusion failed");
                var face = surface.ToBrep();
                Require(face != null, "A side extrusion could not become a BREP face");
                faces.Add(face);
            }
    }

    static Brep Build(Model model)
    {
        var sides = new List<Brep>();
        Brep[] joined = null;
        try
        {
            AddSideFaces(sides, model.Outer, model.Height);
            AddSideFaces(sides, model.Inner, model.Height - model.Wall);
            sides.Add(BuildCap(model.Outer, model.Inner, 0.0));
            sides.Add(BuildCap(model.Outer, new Segment[0], model.Height));
            if (model.Wall > 0.0)
                sides.Add(BuildCap(model.Inner, new Segment[0], model.Height - model.Wall));
            joined = Brep.JoinBreps(sides, JoinTolerance);
            Require(joined != null && joined.Length == 1, "Rhino did not join all faces into one body");
            var body = joined[0];
            if (body.SolidOrientation == BrepSolidOrientation.Inward) body.Flip();
            Require(body.IsSolid && body.IsValid && body.SolidOrientation == BrepSolidOrientation.Outward,
                    "Rhino body is not one valid closed, outward-oriented solid");
            Require(body.Faces.Count == sides.Count, "Unexpected joined face count");
            joined = null;  // The caller owns this one Brep.
            return body;
        }
        finally
        {
            foreach (var face in sides) face.Dispose();
            if (joined != null) foreach (var body in joined) body.Dispose();
        }
    }

    static BrepFace FlatFace(Brep solid, double z)
    {
        var faces = solid.Faces.Where(face =>
        {
            if (!face.IsPlanar(JoinTolerance)) return false;
            var bbox = face.GetBoundingBox(true);
            return bbox.IsValid && Math.Abs(bbox.Min.Z - z) < GeometryTolerance
                   && Math.Abs(bbox.Max.Z - z) < GeometryTolerance;
        }).ToArray();
        Require(faces.Length == 1, "Expected one planar face at Z=" + z);
        return faces[0];
    }

    static double CurveDistance(Curve reference, Curve readback, bool reverse)
    {
        double maximum = 0.0;
        // Compare both directions so a coincident subset cannot pass.
        for (int i = 0; i < SamplesPerContourSegment; i++)
        {
            double x = (double)i / (SamplesPerContourSegment - 1);
            var p = reference.PointAt(reference.Domain.ParameterAt(x));
            var q = readback.PointAt(readback.Domain.ParameterAt(reverse ? 1.0 - x : x));
            maximum = Math.Max(maximum, p.DistanceTo(q));
        }
        if (maximum <= GeometryTolerance) return maximum;

        // Different Rhino parameter ranges are legitimate; refine geometric distances.
        maximum = 0.0;
        for (int i = 0; i < SamplesPerContourSegment; i++)
        {
            double x = (double)i / (SamplesPerContourSegment - 1);
            var p = reference.PointAt(reference.Domain.ParameterAt(x));
            var q = readback.PointAt(readback.Domain.ParameterAt(x));
            double t1, t2;
            bool onReadback = readback.ClosestPoint(p, out t1);
            bool onReference = reference.ClosestPoint(q, out t2);
            Require(onReadback && onReference, "Native edge projection failed");
            maximum = Math.Max(maximum, Math.Max(p.DistanceTo(readback.PointAt(t1)),
                                                 q.DistanceTo(reference.PointAt(t2))));
        }
        return maximum;
    }

    static double VerifyContour(BrepLoop loop, Segment[] expected, double z)
    {
        var edges = loop.Trims.Select(trim => trim.Edge).Where(edge => edge != null).ToList();
        Require(edges.Count == expected.Length, "Readback contour segment count changed");
        double measured = 0.0;
        foreach (var segment in expected)
            using (var curve = segment.MakeCurve(z))
            {
                int match = -1;
                bool reverse = false;
                for (int i = 0; i < edges.Count; i++)
                {
                    var edge = edges[i];
                    double forward = Math.Max(curve.PointAtStart.DistanceTo(edge.PointAtStart),
                                              curve.PointAtEnd.DistanceTo(edge.PointAtEnd));
                    double backward = Math.Max(curve.PointAtStart.DistanceTo(edge.PointAtEnd),
                                               curve.PointAtEnd.DistanceTo(edge.PointAtStart));
                    if (Math.Min(forward, backward) < GeometryTolerance)
                    {
                        match = i;
                        reverse = backward < forward;
                        break;
                    }
                }
                Require(match >= 0, "Readback is missing a segment at Z=" + z);
                var actual = edges[match];
                Require(actual.Degree == segment.Degree, "Rhino contour degree differs from its input");
                measured = Math.Max(measured, CurveDistance(curve, actual, reverse));
                edges.RemoveAt(match);
            }
        Require(measured <= GeometryTolerance, "Native contour differs by " + measured + " mm");
        return measured;
    }

    static object Verify(Brep actual, Model model)
    {
        Require(actual.IsSolid && actual.IsValid && actual.SolidOrientation == BrepSolidOrientation.Outward,
                "Native readback is not one valid, outward solid");
        var bbox = actual.GetBoundingBox(true);
        Require(bbox.IsValid, "Invalid native bounds");
        double half = model.Width / 2.0;
        double[] measured = { bbox.Min.X, bbox.Min.Y, bbox.Min.Z, bbox.Max.X, bbox.Max.Y, bbox.Max.Z };
        double[] wanted = { -half, -half, 0.0, half, half, model.Height };
        double boundsError = measured.Zip(wanted, (a, b) => Math.Abs(a - b)).Max();
        Require(boundsError <= GeometryTolerance, "Readback bounds differ by " + boundsError + " mm");

        bool shell = model.Wall > 0;
        var top = FlatFace(actual, model.Height);
        var bottom = FlatFace(actual, 0.0);
        Require(top.Loops.Count == 1 && bottom.Loops.Count == (shell ? 2 : 1),
                "Readback planar top or bottom opening changed");
        var contours = new Dictionary<string, double>();
        contours["outer_top_mm"] = VerifyContour(top.OuterLoop, model.Outer, model.Height);
        contours["outer_bottom_mm"] = VerifyContour(bottom.OuterLoop, model.Outer, 0.0);
        if (shell)
        {
            var ceiling = FlatFace(actual, model.Height - model.Wall);
            Require(ceiling.Loops.Count == 1, "Unexpected hole in Rhino interior ceiling");
            contours["inner_bottom_mm"] = VerifyContour(
                bottom.Loops.Single(loop => loop.LoopType == BrepLoopType.Inner), model.Inner, 0.0);
            contours["inner_ceiling_mm"] = VerifyContour(ceiling.OuterLoop, model.Inner, model.Height - model.Wall);
            Require(!actual.IsPointInside(new Point3d(0, 0, (model.Height - model.Wall) / 2), JoinTolerance, true)
                    && actual.IsPointInside(new Point3d(0, 0, model.Height - model.Wall / 2), JoinTolerance, true)
                    && actual.IsPointInside(new Point3d(half - model.Wall / 2, 0, model.Height / 2), JoinTolerance, true),
                    "Expected hollow cavity, full roof, and wall material are not present");
        }
        else
            Require(actual.IsPointInside(new Point3d(0, 0, model.Height / 2), JoinTolerance, true),
                    "Expected solid material is missing from the center");

        double maximumSurfaceDifference = 0.0;
        foreach (var p in model.SurfaceSamples)
        {
            var nearest = actual.ClosestPoint(p);
            Require(nearest.IsValid, "Missing native surface for reference point");
            maximumSurfaceDifference = Math.Max(maximumSurfaceDifference, p.DistanceTo(nearest));
        }
        Require(maximumSurfaceDifference <= GeometryTolerance, "Native surface samples changed");
        double volume = actual.GetVolume(1e-9, 1e-7);
        double relativeVolumeDifference = Math.Abs(volume / model.Volume - 1);
        Require(volume > 0 && relativeVolumeDifference < RelativeVolumeTolerance,
                "Rhino volume differs from reference: " + volume + " versus " + model.Volume);

        return new
        {
            passed = true, units = "mm", solid_count = 1, bounds_mm = measured,
            bounds_max_difference_mm = boundsError, volume_mm3 = volume,
            relative_volume_difference = relativeVolumeDifference, bottom_open = shell,
            top_plate_thickness_mm = shell ? (double?)model.Wall : null,
            face_count = actual.Faces.Count, contour_errors_mm = contours,
            samples_per_contour_segment = SamplesPerContourSegment,
            reference_surface_sample_count = model.SurfaceSamples.Length,
            reference_surface_max_difference_mm = maximumSurfaceDifference
        };
    }

    static object Export(Model model)
    {
        Require(Sha256(model.Step).Equals(model.StepHash, StringComparison.OrdinalIgnoreCase),
                "Paired STEP hash differs from the validated geometry manifest");
        Directory.CreateDirectory(Path.GetDirectoryName(model.Output));
        string pending = Path.Combine(Path.GetDirectoryName(model.Output),
            Path.GetFileNameWithoutExtension(model.Output) + ".rhino-pending.3dm");
        try
        {
            using (var shape = Build(model))
            using (var doc = RhinoDoc.CreateHeadless(null))
            {
                Require(doc != null, "Could not create a Rhino document");
                doc.ModelUnitSystem = UnitSystem.Millimeters;
                doc.ModelAbsoluteTolerance = JoinTolerance;
                using (var attributes = new ObjectAttributes())
                {
                    attributes.Name = model.Id;
                    Require(doc.Objects.AddBrep(shape, attributes) != Guid.Empty, "Could not add Rhino solid");
                }
                Require(doc.WriteFile(pending, new FileWriteOptions
                {
                    SuppressAllInput = true, SuppressDialogBoxes = true,
                    IncludeRenderMeshes = false, IncludePreviewImage = false, FileVersion = 8
                }), "Could not save Rhino 3DM");
            }

            object proof;
            using (var document = RhinoDoc.OpenHeadless(pending))
            {
                Require(document != null && document.ModelUnitSystem == UnitSystem.Millimeters,
                        "Native Rhino reopen failed or document unit changed");
                var objects = document.Objects.ToArray();
                Require(objects.Length == 1 && objects[0].Attributes.Name == model.Id,
                        "Expected exactly one named Rhino geometry object");
                var body = objects[0].Geometry as Brep;
                Require(body != null, "Native file does not contain a BREP body");
                proof = Verify(body, model);
            }
            ReplaceFile(pending, model.Output);
            return new
            {
                id = model.Id, passed = true, output = model.Output,
                output_sha256 = Sha256(model.Output), step_sha256 = model.StepHash,
                step_imported = false, native_reopen_performed = true, readback = proof
            };
        }
        finally
        {
            if (File.Exists(pending)) File.Delete(pending);
        }
    }

    public static void Run(string rhinoSystem, string input, string report, string onlyModel)
    {
        var json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue, RecursionLimit = 300 };
        var packet = Map(json.DeserializeObject(File.ReadAllText(input)));
        Require(Convert.ToInt32(packet["schema_version"], CultureInfo.InvariantCulture) == 1,
                "Unsupported native geometry manifest schema");
        var models = Array(packet["models"]).Select(x => new Model(x))
            .Where(x => String.IsNullOrEmpty(onlyModel) || x.Id == onlyModel).ToArray();
        Require(models.Length > 0 && models.Select(x => x.Id).Distinct().Count() == models.Length
                && models.Select(x => x.Output).Distinct(StringComparer.OrdinalIgnoreCase).Count() == models.Length,
                "Missing or duplicate Rhino manifest entries");
        var results = new List<object>();
        var failures = new List<string>();
        string engineFailure = null;
        try
        {
            Require(SetDllDirectory(rhinoSystem), "Cannot set the Rhino DLL directory");
            Console.WriteLine("Starting the RhinoCore runtime for " + models.Length + " document(s).");
            using (var core = new RhinoCore(new[] { "/nosplash", "/notemplate" }, WindowStyle.NoWindow))
                foreach (var model in models)
                {
                    try
                    {
                        Console.WriteLine(model.Id + ": constructing and reopening native Rhino solid.");
                        results.Add(Export(model));
                        Console.WriteLine(model.Id + ": native Rhino readback passed.");
                    }
                    catch (Exception error)
                    {
                        failures.Add(model.Id);
                        results.Add(new { id = model.Id, passed = false, error = error.ToString() });
                        Console.Error.WriteLine(model.Id + ": " + error.Message);
                    }
                }
        }
        catch (Exception error)
        {
            engineFailure = error.ToString();
        }
        finally
        {
            bool passed = engineFailure == null && failures.Count == 0 && results.Count == models.Length;
            var record = new
            {
                schema_version = 1, passed = passed, engine = "Rhino 8 RhinoCommon",
                method = "Direct planar curves and linear extrusion surfaces; native 3DM reopen",
                manifest_sha256 = Sha256(input), model_count = models.Length,
                engine_failure = engineFailure, models = results
            };
            var path = Path.GetFullPath(report);
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            var pending = path + ".pending";
            File.WriteAllText(pending, json.Serialize(record), new UTF8Encoding(false));
            ReplaceFile(pending, path);
        }
        Require(engineFailure == null && failures.Count == 0 && results.Count == models.Length,
                "Rhino batch failed. See " + report + (engineFailure == null ? "" : ": " + engineFailure));
    }
}
