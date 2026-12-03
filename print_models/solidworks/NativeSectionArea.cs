using System;
using System.Collections.Generic;
using System.Linq;
using SolidWorks.Interop.sldworks;

// Green's theorem on the actual horizontal BREP edges avoids cancellation errors
// in the global mass property integrator for thin, high-order offset shells.
internal static class NativeSectionArea
{
    private static readonly double[] Nodes = {
        .1834346424956498, .5255324099163290, .7966664774136267, .9602898564975363
    };
    private static readonly double[] Weights = {
        .3626837833783620, .3137066458778873, .2223810344533745, .1012285362903763
    };

    private sealed class BoundaryEdge
    {
        public double[] Start, End;
        public double SignedArea;
    }

    private static double[] Evaluate(Edge edge, Curve curve, double u, int derivatives)
    {
        int expected = 3*(1+derivatives);
        var data = edge.Evaluate2(u, derivatives) as Array;
        if (data != null && data.Length == expected+1)
        {
            var values = data.Cast<object>().Select(Convert.ToDouble).ToArray();
            if ((BitConverter.DoubleToInt64Bits(values[expected]) & 0xffffffffL) == 1) return values;
        }
        data = curve.Evaluate2(u, derivatives) as Array;
        if (data != null && data.Length >= expected) return data.Cast<object>().Select(Convert.ToDouble).ToArray();
        throw new InvalidOperationException("Native cap-edge evaluation is unavailable for type " + curve.Identity() +
            ", order " + derivatives + ", returned length " + (data == null ? -1 : data.Length) + ".");
    }

    private static double GreenIntegrand(Edge edge, Curve curve, double u)
    {
        var values = Evaluate(edge, curve, u, 1);
        return (values[0]*values[4] - values[1]*values[3])*500000;
    }

    private static double Quadrature(Edge edge, Curve curve, double a, double b)
    {
        double center = (a+b)/2, radius = (b-a)/2, sum = 0;
        for (int i = 0; i < Nodes.Length; ++i)
        {
            double offset = radius*Nodes[i];
            sum += Weights[i]*(GreenIntegrand(edge, curve, center-offset) + GreenIntegrand(edge, curve, center+offset));
        }
        return radius*sum;
    }

    private static double Refine(Edge edge, Curve curve, double a, double b, double combined, double tolerance, int depth)
    {
        double center = (a+b)/2;
        double left = Quadrature(edge, curve, a, center), right = Quadrature(edge, curve, center, b);
        if (Math.Abs(left+right-combined) <= tolerance) return left+right;
        if (depth == 0) throw new InvalidOperationException("Native cap area quadrature did not converge.");
        return Refine(edge, curve, a, center, left, tolerance/2, depth-1)
             + Refine(edge, curve, center, b, right, tolerance/2, depth-1);
    }

    private static BoundaryEdge Integrate(Edge edge)
    {
        var parameters = edge.GetCurveParams3();
        var curve = (Curve)edge.GetCurve();
        try
        {
            double a = parameters.UMinValue, b = parameters.UMaxValue;
            if (!(b > a)) throw new InvalidOperationException("Invalid parameter range of a native cap edge.");
            var start = Evaluate(edge, curve, a, 0);
            var end = Evaluate(edge, curve, b, 0);
            double area = curve.IsLine()
                ? (start[0]*end[1] - start[1]*end[0])*500000
                : Refine(edge, curve, a, b, Quadrature(edge, curve, a, b), 1e-7, 10);
            return new BoundaryEdge { Start = start, End = end, SignedArea = area };
        }
        finally { SwSession.Release(curve); SwSession.Release(parameters); }
    }

    private static bool SamePoint(double[] a, double[] b)
    {
        const double meters = 1e-7;
        double x = a[0]-b[0], y = a[1]-b[1], z = a[2]-b[2];
        return x*x+y*y+z*z <= meters*meters;
    }

    public static double Measure(Face2 face)
    {
        if (face.GetLoopCount() != 1) throw new InvalidOperationException("Expected a one-loop cross-section face.");
        var edgeRefs = (object[])face.GetEdges();
        var remaining = new List<BoundaryEdge>();
        try { foreach (Edge edge in edgeRefs) remaining.Add(Integrate(edge)); }
        finally { SwSession.ReleaseAll(edgeRefs); }
        if (remaining.Count < 4) throw new InvalidOperationException("Invalid native cross-section edge count.");

        // Stitch physical endpoints instead of assuming native arrays are ordered
        // or that each edge uses the same curve parameter orientation.
        var first = remaining[0];
        var current = first.End;
        double area = first.SignedArea;
        remaining.RemoveAt(0);
        while (remaining.Count != 0)
        {
            int index = remaining.FindIndex(candidate => SamePoint(candidate.Start, current) || SamePoint(candidate.End, current));
            if (index < 0) throw new InvalidOperationException("Native cross-section chain has a gap.");
            var edge = remaining[index];
            bool forward = SamePoint(edge.Start, current);
            area += forward ? edge.SignedArea : -edge.SignedArea;
            current = forward ? edge.End : edge.Start;
            remaining.RemoveAt(index);
        }
        if (!SamePoint(current, first.Start)) throw new InvalidOperationException("Native cross-section chain is open.");
        return Math.Abs(area);
    }
}
